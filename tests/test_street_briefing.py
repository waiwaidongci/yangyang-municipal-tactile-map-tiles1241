"""Regression tests for street inventory rollup and joint-duty-room briefings.

Covers the reported aggregation defect (one-street view / duplicate sheet must
not change the inventory-wide total), the 80 ms internal query budget, the
epistemic interval solver (including the 甲乙丙丁 worked trade-off), issue
numbers/readback, retry idempotency, concurrent supplements, and the
cross-cutoff re-inspection / late-record rules.
"""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import threading
import time
import unittest

from service.application import Application
from service.domain import briefing, workflow
from service.http_api import ApiServer


class StreetWorkbench(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "street.sqlite3"
        self.app = Application(self.path, workflow.configure, workflow.ACTIONS,
                               workflow.REPLAY_ACTIONS)

    def dispatch(self, action, data, request_id=None):
        result, replayed = self.app.dispatch(action, data, request_id)
        return result

    def seed_three_streets(self):
        self.dispatch("submit-street-inspection", {
            "form_id": "north-form-1", "street": "北街",
            "observed_at": 1796846400,
            "anomalies": [{"anomaly_id": "north-material-1",
                           "rule": "material_reconciliation", "residual": 1}]})
        self.dispatch("submit-street-inspection", {
            "form_id": "south-form-1", "street": "南街",
            "observed_at": 1796846410,
            "anomalies": [{"anomaly_id": "south-material-1",
                           "rule": "material_reconciliation", "residual": 1}]})
        self.dispatch("submit-street-inspection", {
            "form_id": "west-form-1", "street": "西街",
            "observed_at": 1796846420, "anomalies": []})


class InventoryRollupTests(StreetWorkbench):
    def test_three_streets_report_two_open_cases(self):
        self.seed_three_streets()
        summary = self.dispatch("street-inventory-summary", {})
        self.assertEqual(summary["inventory_version"], 1)
        self.assertEqual(summary["total_open_anomalies"], 2)
        self.assertEqual(summary["total_open_cases"], 2)
        self.assertEqual(summary["street_count"], 3)
        self.assertEqual(summary["streets_with_repair"], 2)
        by_street = {row["street"]: row for row in summary["streets"]}
        self.assertEqual(by_street["北街"]["open_anomalies"], 1)
        self.assertTrue(by_street["北街"]["needs_repair"])
        self.assertEqual(by_street["南街"]["open_anomalies"], 1)
        self.assertFalse(by_street["西街"]["needs_repair"])

    def test_single_street_view_still_reports_inventory_total(self):
        self.seed_three_streets()
        scoped = self.dispatch("street-inventory-summary", {"street": "西街"})
        # The internal grand total is always the whole inventory version.
        self.assertEqual(scoped["total_open_anomalies"], 2)
        self.assertEqual(scoped["street_scope"]["open_anomalies"], 0)
        self.assertFalse(scoped["street_scope"]["needs_repair"])
        self.assertEqual([a["street"] for a in scoped["anomalies"]], [])

        latest = self.dispatch("street-inventory-summary", {"street": "北街", "limit": 1})
        self.assertEqual(latest["total_open_anomalies"], 2)
        self.assertEqual(latest["street_scope"]["open_anomalies"], 1)

    def test_duplicate_identical_sheet_does_not_zero_the_total(self):
        self.seed_three_streets()
        # Exact replay of the same sheet identifier.
        replay = self.dispatch("submit-street-inspection", {
            "form_id": "west-form-1", "street": "西街",
            "observed_at": 1796846420, "anomalies": []})
        self.assertTrue(replay["replayed"])
        # A new sheet carrying the same inspection content (the officer handed
        # in another identical 巡检单) must not duplicate or erase anything.
        again = self.dispatch("submit-street-inspection", {
            "form_id": "west-form-2", "street": "西街", "revision": 2,
            "observed_at": 1796846430, "anomalies": []})
        self.assertFalse(again["replayed"])
        summary = self.dispatch("street-inventory-summary", {})
        self.assertEqual(summary["total_open_anomalies"], 2)
        self.assertEqual(summary["streets_with_repair"], 2)

    def test_conflicting_reuse_of_form_id_is_rejected(self):
        self.seed_three_streets()
        from service.errors import ServiceError
        with self.assertRaises(ServiceError) as caught:
            self.dispatch("submit-street-inspection", {
                "form_id": "north-form-1", "street": "北街",
                "anomalies": [{"anomaly_id": "changed"}]})
        self.assertEqual(caught.exception.status, 409)

    def test_twenty_internal_queries_meet_80ms_budget(self):
        self.seed_three_streets()
        # Warm the connection/schema paths outside the measured budget.
        self.dispatch("street-inventory-summary", {})
        durations = []
        lock = threading.Lock()

        def officer():
            local = []
            for _ in range(10):
                start = time.perf_counter()
                self.dispatch("street-inventory-summary", {})
                local.append((time.perf_counter() - start) * 1000)
            with lock:
                durations.extend(local)

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda _: officer(), range(2)))
        self.assertEqual(len(durations), 20)
        fast = sum(duration <= 80.0 for duration in durations)
        self.assertGreaterEqual(fast, 19, msg=f"durations={sorted(durations)}")
        self.assertLess(max(durations), 800)  # sanity: no pathological stall

    def test_legacy_inventory_incidents_rollup_is_version_wide(self):
        """The pre-existing list-inventory-incidents entry had the same defect:
        its limit truncated the scanned streams (limit=1 looked at only the
        newest street and reported that street's count)."""
        # Build the catalog and three per-street inspection streams directly.
        self.dispatch("stage-tactile-map-stock", {"feed": "street-map", "rows": [
            {"id": f"tile-{sid}", "kind": "walkway", "lot": f"lot-{sid}",
             "scale": 250, "material": "resin",
             "ports": {"north": "wall", "east": "wall", "south": "wall", "west": "wall"},
             "wear": 2} for sid in ("north", "south", "west")]})
        self.dispatch("publish-tactile-map-stock",
                      {"feed": "street-map", "expected_version": 0, "reason": "v1"})

        def frame(street, revision, at, material, event=None):
            return {"stream": f"stream-{street}", "revision": revision,
                    "inventory_version": 1, "observed_at": at,
                    "measurements": [{
                        "event": event or f"scan-{street}-{revision}", "kind": "tile",
                        "tile": f"tile-{street}", "available": True,
                        "measured_scale": 250, "measured_material": material}]}

        self.dispatch("measure-tile-inspections", frame("north", 1, 1796846400, "rubber"))
        self.dispatch("measure-tile-inspections", frame("south", 1, 1796846410, "rubber"))
        self.dispatch("measure-tile-inspections", frame("west", 1, 1796846420, "resin"))
        full = self.dispatch("list-inventory-incidents", {})
        self.assertEqual(full["total_open_incidents"], 2)
        # The one-street / latest-street view must still report the whole total.
        one = self.dispatch("list-inventory-incidents", {"limit": 1})
        self.assertEqual(one["total_open_incidents"], 2)
        self.assertEqual(len(one["streams_with_incidents"]), 1)
        scoped = self.dispatch("list-inventory-incidents", {"stream": "stream-west"})
        self.assertEqual(scoped["total_open_incidents"], 2)
        self.assertEqual(scoped["stream_scope"]["open_incidents"], 0)
        # West hands in the same sheet again (new revision, identical content).
        self.dispatch("measure-tile-inspections",
                      frame("west", 2, 1796846430, "resin", event="scan-west-1"))
        after = self.dispatch("list-inventory-incidents", {"limit": 1})
        self.assertEqual(after["total_open_incidents"], 2)

        durations = []
        for _ in range(20):
            start = time.perf_counter()
            self.dispatch("list-inventory-incidents", {})
            durations.append((time.perf_counter() - start) * 1000)
        self.assertGreaterEqual(sum(d <= 80 for d in durations), 19)


class SolverWorkedExampleTests(unittest.TestCase):
    """The 甲乙丙丁 trade-off from the task statement."""

    STATES = {"甲": 1, "乙": 0, "丙": 1, "丁": 0}
    MORNING = [{"district": "甲乙早报", "streets": ["甲", "乙"], "lo": 1, "hi": 1}]
    NIGHT = {"district": "夜班甲丁", "streets": ["甲", "丁"]}
    MATERIAL = {"district": "材料站乙丙丁", "streets": ["乙", "丙", "丁"]}

    def test_night_first_gives_night_exact_material_upper_two(self):
        plans = briefing.solve_same_cutoff(
            self.STATES, [self.NIGHT, self.MATERIAL], self.MORNING)
        self.assertEqual([(p.district, p.lo, p.hi) for p in plans],
                         [("夜班甲丁", 1, 1), ("材料站乙丙丁", 1, 2)])
        night, material = plans
        self.assertTrue(night.exact)
        self.assertEqual(material.range_text(), "1–2")
        self.assertEqual(material.public_record(2)["upper_bound"], 2)

    def test_material_first_gives_material_exact_night_upper_two(self):
        plans = briefing.solve_same_cutoff(
            self.STATES, [self.MATERIAL, self.NIGHT], self.MORNING)
        self.assertEqual([(p.district, p.lo, p.hi) for p in plans],
                         [("材料站乙丙丁", 1, 1), ("夜班甲丁", 0, 2)])

    def test_all_exact_would_force_every_street(self):
        # Publishing exact counts for both new districts on top of the morning
        # exact constraint uniquely determines every street state.
        feasible, masks = briefing.evaluate(
            4, [((0, 1), 1, 1), ((0, 3), 1, 1), ((1, 2, 3), 1, 1)], [0, 1, 2, 3])
        self.assertTrue(feasible)
        self.assertTrue(all(mask in (1, 2) for mask in masks.values()))

    def test_single_district_exact_keeps_ambiguity_when_count_allows(self):
        # Two of three streets pending: exact 2 still leaves each street either
        # pending or clean in some consistent world.
        plans = briefing.solve_same_cutoff(
            {"北": 1, "南": 1, "西": 0},
            [{"district": "三街", "streets": ["北", "南", "西"]}], [])
        self.assertEqual([(p.lo, p.hi) for p in plans], [(2, 2)])
        # All three pending: exact 3 would unmask every street -> [2, 3].
        plans2 = briefing.solve_same_cutoff(
            {"北": 1, "南": 1, "西": 1},
            [{"district": "三街", "streets": ["北", "南", "西"]}], [])
        self.assertEqual([(p.lo, p.hi) for p in plans2], [(2, 3)])


class BriefingLifecycleTests(StreetWorkbench):
    T = 1796846400
    STATES = {"甲": 1, "乙": 0, "丙": 1, "丁": 0}

    def issue(self, key, districts, **extra):
        data = {"signing_key": key, "issuer": "联合值班室签发人", "cutoff_at": self.T,
                "states": self.STATES, "districts": districts}
        data.update(extra)
        return self.dispatch("issue-street-briefing", data)

    def test_morning_then_supplement_matches_worked_example(self):
        morning = self.issue("morning-ab",
                              [{"district": "甲乙片区", "streets": ["甲", "乙"]}])
        self.assertEqual(morning["issue_no"], 1)
        self.assertEqual(morning["ranges"], {"甲乙片区": [1, 1]})
        self.assertTrue(morning["districts"][0]["exact"])

        supplement = self.issue("night-material", [
            {"district": "夜班甲丁", "streets": ["甲", "丁"]},
            {"district": "材料站乙丙丁", "streets": ["乙", "丙", "丁"]}],
            kind="supplement", issuer="夜班+材料站")
        self.assertEqual(supplement["issue_no"], 2)
        self.assertEqual(supplement["ranges"],
                         {"夜班甲丁": [1, 1], "材料站乙丙丁": [1, 2]})
        for street, explanation in supplement["two_explanations"].items():
            self.assertTrue(explanation["needs_repair_possible"], street)
            self.assertTrue(explanation["no_repair_possible"], street)

        # Public readback by issue number carries the signing-time districts
        # and the original published numbers, but no internal truth.
        readback = self.dispatch("read-street-briefing", {"issue_no": 2})
        self.assertEqual(readback["issue_no"], 2)
        self.assertEqual(readback["ranges"],
                         {"夜班甲丁": [1, 1], "材料站乙丙丁": [1, 2]})
        self.assertEqual(readback["districts"][1]["upper_bound"], 2)
        self.assertNotIn("true_counts", readback)
        self.assertNotIn("street_states", readback)
        self.assertIn("夜班甲丁", readback["bulletin"])

        internal = self.dispatch("inspect-street-briefing", {"issue_no": 2})
        self.assertEqual(internal["true_counts"]["材料站乙丙丁"], 1)
        self.assertEqual(internal["street_states"]["丙"], 1)

    def test_retry_signing_returns_same_issue_without_new_number(self):
        payload = {"signing_key": "retry-key", "issuer": "值班员", "cutoff_at": self.T,
                   "states": self.STATES,
                   "districts": [{"district": "甲乙片区", "streets": ["甲", "乙"]}]}
        first = self.dispatch("issue-street-briefing", payload)
        second = self.dispatch("issue-street-briefing", dict(payload))
        self.assertEqual(first["issue_no"], second["issue_no"])
        self.assertTrue(second["replayed"])
        # A retry without any client key is still the same content signing.
        auto_payload = {k: v for k, v in payload.items() if k != "signing_key"}
        auto_first = self.dispatch("issue-street-briefing", auto_payload)
        auto_second = self.dispatch("issue-street-briefing", dict(auto_payload))
        self.assertEqual(auto_first["issue_no"], 2)
        self.assertEqual(auto_second["issue_no"], 2)
        self.assertTrue(auto_second["replayed"])
        listing = self.dispatch("list-street-briefings", {"limit": 50})
        self.assertEqual(listing["total_issues"], 2)

    def test_same_key_different_payload_conflicts(self):
        from service.errors import ServiceError
        self.issue("k", [{"district": "a", "streets": ["甲"]}])
        with self.assertRaises(ServiceError) as caught:
            self.issue("k", [{"district": "b", "streets": ["乙"]}])
        self.assertEqual(caught.exception.code, "signing_key_conflict")

    def test_unknown_issue_readback_is_404(self):
        from service.errors import ServiceError
        with self.assertRaises(ServiceError) as caught:
            self.dispatch("read-street-briefing", {"issue_no": 99})
        self.assertEqual(caught.exception.status, 404)
        self.assertEqual(caught.exception.code, "briefing_unknown")

    def test_invalid_district_input_is_422(self):
        from service.errors import ServiceError
        with self.assertRaises(ServiceError) as caught:
            self.dispatch("issue-street-briefing", {"issuer": "x", "cutoff_at": self.T,
                                                    "districts": []})
        self.assertEqual(caught.exception.status, 422)
        with self.assertRaises(ServiceError):
            self.dispatch("issue-street-briefing", {"issuer": "x", "cutoff_at": self.T,
                                                    "districts": [{"district": "d",
                                                                    "streets": []}]})

    def test_concurrent_same_cutoff_supplements_stay_consistent(self):
        self.issue("morning", [{"district": "甲乙", "streets": ["甲", "乙"]}])
        payloads = [
            ("shift-night", [{"district": "甲丁", "streets": ["甲", "丁"]}]),
            ("shift-material", [{"district": "乙丙丁", "streets": ["乙", "丙", "丁"]}]),
        ]

        def sign(item):
            key, districts = item
            return self.issue(key, districts, kind="supplement", issuer=key)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(sign, payloads))
        numbers = sorted(r["issue_no"] for r in results)
        self.assertEqual(numbers, [2, 3])

        # Verify the cumulative public record (all published ranges at the
        # shared cutoff) is jointly satisfiable and leaves every street both
        # explanations -- the property the later signer must guarantee.
        with self.app.storage.connection() as db:
            history = briefing.load_history(db)
        streets = sorted({s for issue in history for d in issue["districts"]
                          for s in d["streets"]} | set(self.STATES))
        idx = {s: i for i, s in enumerate(streets)}
        model_constraints = []
        for issue in history:
            self.assertEqual(issue["cutoff_at"], self.T)
            for d in issue["districts"]:
                model_constraints.append(
                    (tuple(idx[s] for s in d["streets"]), d["lo"], d["hi"]))
        feasible, masks = briefing.evaluate(len(streets), model_constraints,
                                            [idx[s] for s in self.STATES])
        self.assertTrue(feasible)
        self.assertTrue(all(masks[idx[s]] == 3 for s in self.STATES))

        # Each issue is independently readable with its original ranges.
        for number in numbers:
            record = self.dispatch("read-street-briefing", {"issue_no": number})
            self.assertTrue(record["districts"])

    def test_late_records_apply_next_issue_and_old_upper_bound_stands(self):
        self.seed_three_streets()
        first = self.dispatch("issue-street-briefing", {
            "signing_key": "period-1", "issuer": "值班员", "cutoff_at": self.T,
            "districts": [{"district": "三街片区", "streets": ["北街", "南街", "西街"]}]})
        self.assertEqual(first["ranges"], {"三街片区": [2, 2]})
        old = self.dispatch("read-street-briefing", {"issue_no": first["issue_no"]})
        self.assertEqual(old["districts"][0]["upper_bound"], 2)

        # A late West inspection arrives after the cutoff: West now has a case.
        self.dispatch("submit-street-inspection", {
            "form_id": "west-late-recheck", "street": "西街", "revision": 2,
            "observed_at": self.T + 3600,
            "anomalies": [{"anomaly_id": "west-material-1",
                           "rule": "material_reconciliation", "residual": 1}]})
        # The already-published issue is immutable.
        old_after = self.dispatch("read-street-briefing", {"issue_no": first["issue_no"]})
        self.assertEqual(old_after["ranges"], {"三街片区": [2, 2]})
        internal_old = self.dispatch("inspect-street-briefing", {"issue_no": 1})
        self.assertEqual(internal_old["street_states"]["西街"], 0)

        second = self.dispatch("issue-street-briefing", {
            "signing_key": "period-2", "issuer": "值班员", "cutoff_at": self.T + 86400,
            "reinspected": ["西街"],
            "districts": [{"district": "三街片区", "streets": ["北街", "南街", "西街"]}]})
        self.assertEqual(second["issue_no"], 2)
        # Truth is now 3/3 pending; exact 3 would unmask all streets, so the
        # tightest deniability-preserving range is [2, 3] and material keeps
        # the old issue's upper bound 2 when it claims with 刊号 1.
        self.assertEqual(second["true_counts"]["三街片区"], 3)
        self.assertEqual(second["ranges"]["三街片区"], [2, 3])
        self.assertEqual(old["districts"][0]["upper_bound"], 2)


class BriefingHttpTests(StreetWorkbench):
    def test_http_entry_discovers_and_serves_briefing_actions(self):
        api = ApiServer(("127.0.0.1", 0), self.app)
        self.addCleanup(api.server_close)
        worker = threading.Thread(target=api.serve_forever, kwargs={"poll_interval": 0.02},
                                  daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(api.shutdown)
        host, port = api.server_address[:2]

        def request(method, path, body=None):
            conn = HTTPConnection(host, port, timeout=5)
            self.addCleanup(conn.close)
            raw = json.dumps(body).encode() if body is not None else None
            headers = {"Content-Type": "application/json"} if body is not None else {}
            conn.request(method, path, raw, headers)
            response = conn.getresponse()
            return response.status, json.loads(response.read())

        status, actions_body = request("GET", "/v1/actions")
        self.assertEqual(status, 200)
        actions = actions_body["actions"]
        self.assertIn("issue-street-briefing", actions)
        self.assertIn("street-inventory-summary", actions)

        self.seed_three_streets()
        status, body = request("POST", "/v1/actions/street-inventory-summary", {})
        self.assertEqual(status, 200)
        self.assertEqual(body["result"]["total_open_anomalies"], 2)
        self.assertFalse(body["replayed"])

        status, body = request("POST", "/v1/actions/issue-street-briefing", {
            "signing_key": "http-sign", "issuer": "http-duty", "cutoff_at": 1796846400,
            "districts": [{"district": "三街", "streets": ["北街", "南街", "西街"]}]})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["result"]["issue_no"], 1)
        status, body = request("POST", "/v1/actions/read-street-briefing", {"issue_no": 1})
        self.assertEqual(status, 200)
        self.assertEqual(body["result"]["ranges"]["三街"], [2, 2])

        # Public read-back also available as a GET route by 刊号.
        status, got = request("GET", "/v1/briefings/1")
        self.assertEqual(status, 200)
        self.assertEqual(got["ranges"]["三街"], [2, 2])
        self.assertNotIn("true_counts", got)
        status, listing = request("GET", "/v1/briefings")
        self.assertEqual(status, 200)
        self.assertEqual(listing["total_issues"], 1)
        status, missing = request("GET", "/v1/briefings/999")
        self.assertEqual(status, 404)
        self.assertEqual(missing["error"]["code"], "briefing_unknown")


if __name__ == "__main__":
    unittest.main()
