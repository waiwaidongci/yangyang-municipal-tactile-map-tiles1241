"""Issue public street-repair briefings for the joint duty room.

A briefing answers *how many streets* in each circled district need repair
(a street with several material cases still counts as one).  Every published
range must contain the true count at the cutoff and, taken together with all
earlier publications and the public re-inspection names, must still leave
every street with both a ``待修`` and a ``无须维修`` explanation.

The narrowing rule from the task is implemented as a monotone coordinate
climb: districts are tightened in the issuer's circling order, each endpoint
is moved toward the true count one step at a time and a move is accepted only
while the whole constraint system stays feasible and every current street
remains two-sided.  A final fixed-point pass guarantees that no single
district can be narrowed without loosening the others.
"""
from dataclasses import dataclass
import json
import time

from ..codec import encode, payload_hash
from ..errors import ServiceError
from . import street_inventory as si
from .inventory import number, text, timestamp

EN_DASH = "–"


# ---------------------------------------------------------------------------
# Pure constraint solver over binary street states
# ---------------------------------------------------------------------------

def evaluate(n_vars, constraints, targets=()):
    """Explore binary assignments.

    ``constraints`` is a list of ``(member_indices, lo, hi)`` integer ranges.
    Returns ``(feasible, masks)`` where ``masks[target]`` is a two-bit mask of
    values (bit 0: value 0 seen, bit 1: value 1 seen) across the solutions
    found.  Search stops once every target is two-sided.
    """
    constraints = [(tuple(members), lo, hi) for members, lo, hi in constraints]
    participation = [0] * n_vars
    for members, _, _ in constraints:
        for var in members:
            participation[var] += 1
    order = sorted(range(n_vars), key=lambda var: (-participation[var], var))
    target_set = set(targets)
    masks = {var: 0 for var in target_set}
    assignment = [-1] * n_vars
    found_any = False

    def two_sided():
        return all(mask == 3 for mask in masks.values())

    def prune():
        for members, lo, hi in constraints:
            assigned_sum = 0
            unassigned = 0
            for var in members:
                value = assignment[var]
                if value == -1:
                    unassigned += 1
                else:
                    assigned_sum += value
            if assigned_sum > hi or assigned_sum + unassigned < lo:
                return False
        return True

    def record():
        nonlocal found_any
        found_any = True
        for var in target_set:
            masks[var] |= 1 << assignment[var]

    def dfs(position):
        if two_sided():
            return True
        if position == len(order):
            record()
            return two_sided()
        var = order[position]
        for value in (0, 1):
            assignment[var] = value
            if prune() and dfs(position + 1):
                return True
            assignment[var] = -1
        return False

    dfs(0)
    return found_any, masks


@dataclass(frozen=True)
class DistrictPlan:
    district: str
    streets: tuple
    true_count: int
    lo: int
    hi: int

    @property
    def exact(self):
        return self.lo == self.hi

    def range_text(self):
        return str(self.lo) if self.exact else f"{self.lo}{EN_DASH}{self.hi}"

    def public_record(self, position):
        return {"position": position, "district": self.district,
                "streets": list(self.streets), "lo": self.lo, "hi": self.hi,
                "exact": self.exact, "range": [self.lo, self.hi],
                "lower_bound": self.lo, "upper_bound": self.hi,
                "range_text": self.range_text()}


def narrow_district_ranges(n_vars, base_constraints, district_members, true_counts,
                           targets=(), order=None):
    """Return maximally tight honest ranges for the current districts.

    ``district_members[i]`` are variable indices of district i.  The algorithm
    starts from tautological ``[0, |D|]`` ranges and climbs each coordinate
    inward; accepted moves only shrink total width, so termination is bounded.
    """
    m = len(district_members)
    if order is None:
        order = list(range(m))
    intervals = [[0, len(members)] for members in district_members]

    def valid_with(i, lo, hi):
        constraints = list(base_constraints)
        for j, members in enumerate(district_members):
            if j == i:
                constraints.append((members, lo, hi))
            else:
                constraints.append((members, intervals[j][0], intervals[j][1]))
        feasible, masks = evaluate(n_vars, constraints, targets)
        return feasible and all(mask == 3 for mask in masks.values())

    while True:
        changed = False
        for i in order:
            lo, hi = intervals[i]
            t = true_counts[i]
            while lo < t:  # raise the lower bound toward the true count
                candidate = lo + 1
                if valid_with(i, candidate, hi):
                    lo = candidate
                    changed = True
                else:
                    break
            while hi > t:  # lower the upper bound toward the true count
                candidate = hi - 1
                if valid_with(i, lo, candidate):
                    hi = candidate
                    changed = True
                else:
                    break
            intervals[i] = [lo, hi]
        if not changed:
            break
    return [(lo, hi) for lo, hi in intervals]


def solve_same_cutoff(states, districts, prior_districts=(), street_order=None):
    """Convenience solver for one cutoff (the 甲乙丙丁 worked example).

    ``states`` maps every street in the judgment universe to 0/1.
    ``districts`` is the current circling order; ``prior_districts`` are the
    already published exact/range districts at the same cutoff, each
    ``{"district", "streets", "lo", "hi"}``.
    """
    all_streets = list(street_order or states.keys())
    for spec in [*prior_districts, *districts]:
        for street in spec["streets"]:
            if street not in all_streets:
                all_streets.append(street)
    index = {street: i for i, street in enumerate(all_streets)}
    constraints = [(tuple(index[s] for s in item["streets"]), item["lo"], item["hi"])
                   for item in prior_districts]
    members = [tuple(index[s] for s in spec["streets"]) for spec in districts]
    true_counts = [sum(int(states.get(s, 0)) for s in spec["streets"]) for spec in districts]
    targets = [index[s] for s in all_streets]
    feasible, masks = evaluate(len(all_streets), constraints, targets)
    if not feasible:
        raise ValueError("Published ranges are mutually inconsistent")
    if not all(mask == 3 for mask in masks.values()):
        raise ValueError("Published history already forces a street state")
    ranges = narrow_district_ranges(len(all_streets), constraints, members, true_counts, targets)
    return [DistrictPlan(spec["district"], tuple(spec["streets"]), t, lo, hi)
            for spec, t, (lo, hi) in zip(districts, true_counts, ranges)]


# ---------------------------------------------------------------------------
# Request normalization
# ---------------------------------------------------------------------------

def normalize_districts(raw):
    if isinstance(raw, dict):
        items = [{"district": name, "streets": streets} for name, streets in raw.items()]
    elif isinstance(raw, list):
        items = raw
    else:
        raise ValueError("districts must be an array of district objects or a name→streets object")
    if not 1 <= len(items) <= 20:
        raise ValueError("A briefing needs 1–20 circled districts")
    districts, seen_names = [], set()
    for position, item in enumerate(items, 1):
        if not isinstance(item, dict):
            raise ValueError(f"districts[{position}] must be an object")
        name = si.stable_id(si.pick(item, "district", "name", "area", "zone", "id",
                                    "片区", "片区名", "名称") or "",
                            f"districts[{position}].district", limit=80)
        if name in seen_names:
            raise ValueError(f"Duplicate district identifier {name}")
        seen_names.add(name)
        raw_streets = si.pick(item, "streets", "street_ids", "roads", "members",
                              "streets_cn", "街道", "街名")
        if not isinstance(raw_streets, list) or not 1 <= len(raw_streets) <= 60:
            raise ValueError(f"District {name} needs 1–60 streets")
        streets, seen = [], set()
        for offset, street in enumerate(raw_streets, 1):
            value = si.street_id(street, f"districts[{position}].streets[{offset}]")
            if value in seen:
                raise ValueError(f"District {name} repeats street {value}")
            seen.add(value)
            streets.append(value)
        districts.append({"district": name, "streets": streets})
    return districts


def normalize_request(data):
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object")
    districts = normalize_districts(si.pick(data, "districts", "areas", "zones", "pianqu",
                                          "片区", "片区列表", "分区"))
    issuer = text(si.pick(data, "issuer", "signer", "operator", "signed_by", "by",
                          "签发人", "签发") or "",
                  "issuer", 80)
    cutoff_raw = si.pick(data, "cutoff_at", "cutoff", "deadline", "at", "observed_at",
                         "截单时刻", "截单时间")
    cutoff_at = timestamp(int(cutoff_raw) if cutoff_raw is not None else int(time.time()),
                           "cutoff_at")
    kind = si.pick(data, "kind", "issue_type", "类型", default="regular")
    if kind in ("extra", "supplement_issue", "addendum", "增刊"):
        kind = "supplement"
    if kind not in ("regular", "supplement"):
        raise ValueError("kind must be 'regular' or 'supplement'")
    reinspected_raw = si.pick(data, "reinspected", "reinspection", "rechecked_streets",
                              "reviewed_streets", "recheck", "复查街名", "复查街道",
                              "公开复查", default=[])
    if not isinstance(reinspected_raw, list) or not len(reinspected_raw) <= 60:
        raise ValueError("reinspected must be an array of at most 60 street names")
    reinspected = []
    for street in reinspected_raw:
        value = si.street_id(street, "reinspected")
        if value not in reinspected:
            reinspected.append(value)
    version_raw = si.pick(data, "inventory_version", "version", "库存版本")
    inventory_version = (number(version_raw, "inventory_version", 1, 2**62)
                          if version_raw is not None else None)
    states_raw = si.pick(data, "street_states", "states", "truth", "snapshot",
                          "街态", "街道状态", "各街状态")
    states = None
    if states_raw is not None:
        if not isinstance(states_raw, dict) or not states_raw:
            raise ValueError("street_states must be a nonempty street→0/1 object")
        states = {}
        for street, value in states_raw.items():
            key = si.street_id(street, "street_states")
            if isinstance(value, bool):
                value = int(value)
            if type(value) is not int or value not in (0, 1):
                raise ValueError(f"street_states[{key}] must be 0 or 1")
            states[key] = value
    signing_key = si.pick(data, "signing_key", "idempotency_key", "issue_key", "sign_id",
                          "client_key", "签发键", "幂等键")
    if signing_key is not None:
        signing_key = si.stable_id(str(signing_key), "signing_key", limit=128)
    note = si.optional_text(si.pick(data, "note", "remark", "memo", "备注"), "note", 180)
    order = si.pick(data, "district_order", "order", "顺序", default="payload")
    if order in ("按提交", "原始顺序"):
        order = "payload"
    if order not in ("payload", "sorted"):
        raise ValueError("district_order must be 'payload' or 'sorted'")
    return {"districts": districts, "issuer": issuer, "cutoff_at": cutoff_at, "kind": kind,
            "reinspected": reinspected, "inventory_version": inventory_version,
            "states": states, "signing_key": signing_key, "note": note, "order": order}


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------

def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS briefing_issues (
            issue_no INTEGER PRIMARY KEY,
            signing_key TEXT UNIQUE,
            cutoff_at INTEGER NOT NULL,
            issuer TEXT NOT NULL,
            kind TEXT NOT NULL,
            reinspected TEXT NOT NULL,
            inventory_version INTEGER NOT NULL,
            digest TEXT NOT NULL,
            note TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS briefing_districts (
            issue_no INTEGER NOT NULL REFERENCES briefing_issues(issue_no),
            position INTEGER NOT NULL,
            district TEXT NOT NULL,
            streets TEXT NOT NULL,
            true_count INTEGER NOT NULL,
            lo INTEGER NOT NULL,
            hi INTEGER NOT NULL,
            PRIMARY KEY(issue_no, position)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS briefing_street_snapshot (
            issue_no INTEGER NOT NULL REFERENCES briefing_issues(issue_no),
            street TEXT NOT NULL,
            state INTEGER NOT NULL,
            open_anomalies INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(issue_no, street)
        )
    """)


def load_history(db):
    issues = []
    rows = db.execute("SELECT * FROM briefing_issues ORDER BY issue_no").fetchall()
    for row in rows:
        districts = []
        for drow in db.execute(
                "SELECT * FROM briefing_districts WHERE issue_no=? ORDER BY position",
                (row["issue_no"],)):
            districts.append({"position": drow["position"], "district": drow["district"],
                             "streets": json.loads(drow["streets"]),
                             "true_count": drow["true_count"], "lo": drow["lo"], "hi": drow["hi"]})
        snapshot = {srow["street"]: {"state": srow["state"], "open_anomalies": srow["open_anomalies"]}
                   for srow in db.execute(
                       "SELECT * FROM briefing_street_snapshot WHERE issue_no=?",
                       (row["issue_no"],))}
        issues.append({"issue_no": row["issue_no"], "signing_key": row["signing_key"],
                        "cutoff_at": row["cutoff_at"], "issuer": row["issuer"], "kind": row["kind"],
                        "reinspected": json.loads(row["reinspected"]),
                        "inventory_version": row["inventory_version"], "digest": row["digest"],
                        "note": row["note"], "created_at": row["created_at"],
                        "districts": districts, "snapshot": snapshot})
    return issues


def _canonical_digest(req):
    return payload_hash({"cutoff_at": req["cutoff_at"], "issuer": req["issuer"],
                         "kind": req["kind"], "reinspected": req["reinspected"],
                         "districts": req["districts"], "inventory_version": req["inventory_version"],
                         "states": req["states"], "order": req["order"]})


def build_planning_model(history, req, current_states):
    """Build the cumulative epoch CSP for a prospective signing.

    Variables are ``(cutoff_at, street)`` keys.  Streets carried forward
    (not publicly re-inspected in the new period) are aliased to the most
    recent prior epoch; same-cutoff supplements share one epoch directly.
    """
    alias = {}

    def resolve(key):
        root = key
        while root in alias:
            root = alias[root]
        cursor = key
        while cursor in alias and alias[cursor] != root:
            nxt = alias[cursor]
            alias[cursor] = root
            cursor = nxt
        return root

    def bind(a, b):
        ra, rb = resolve(a), resolve(b)
        if ra != rb:
            alias[ra] = rb

    keys = set()
    constraints = []

    def key_for(cutoff, street):
        return (cutoff, street)

    previous_cutoff = None
    for issue in history:
        t = issue["cutoff_at"]
        epoch_streets = set(issue["snapshot"]) | {s for d in issue["districts"] for s in d["streets"]}
        for street in epoch_streets:
            keys.add(key_for(t, street))
        if previous_cutoff is not None and t != previous_cutoff:
            reinspected = set(issue["reinspected"])
            for street in epoch_streets:
                if street not in reinspected:
                    prior_key = key_for(previous_cutoff, street)
                    if prior_key in keys:
                        bind(key_for(t, street), prior_key)
        for district in issue["districts"]:
            constraints.append(([key_for(t, s) for s in district["streets"]],
                                district["lo"], district["hi"]))
        previous_cutoff = t

    cur_t = req["cutoff_at"]
    current_universe = set(current_states) | {s for d in req["districts"] for s in d["streets"]}
    for street in current_universe:
        keys.add(key_for(cur_t, street))
    if history and cur_t != previous_cutoff:
        reinspected = set(req["reinspected"])
        for street in current_universe:
            if street not in reinspected:
                prior_key = key_for(previous_cutoff, street)
                if prior_key in keys:
                    bind(key_for(cur_t, street), prior_key)
    elif history and cur_t == previous_cutoff:
        # Same-cutoff supplementary issue: the epoch is shared, nothing to bind.
        pass

    canonical = sorted({resolve(key) for key in keys}, key=lambda k: (k[0], k[1]))
    index = {key: i for i, key in enumerate(canonical)}
    var_constraints = []
    for members, lo, hi in constraints:
        var_constraints.append((tuple(index[resolve(k)] for k in members), lo, hi))
    target_indices = sorted({index[resolve(key_for(cur_t, s))] for s in current_universe})
    district_members = [tuple(index[resolve(key_for(cur_t, s))] for s in d["streets"])
                        for d in req["districts"]]
    true_counts = [sum(int(current_states.get(s, 0)) for s in d["streets"])
                   for d in req["districts"]]
    return {"n_vars": len(canonical), "constraints": var_constraints,
            "targets": target_indices, "district_members": district_members,
            "true_counts": true_counts, "current_universe": sorted(current_universe),
            "key_index": index, "resolve": resolve, "canonical": canonical}


def plan(req, history, current_states):
    model = build_planning_model(history, req, current_states)
    feasible, masks = evaluate(model["n_vars"], model["constraints"], model["targets"])
    if not feasible:
        raise ServiceError(409, "briefing_constraint_conflict",
                           "The published ranges cannot all hold at this cutoff")
    forced = [model["canonical"][var][1] for var in model["targets"] if masks[var] != 3]
    if forced:
        raise ServiceError(409, "briefing_deniability_failed",
                           f"Prior publications force the state of {', '.join(forced)}; "
                           "the briefing cannot leave both explanations")
    order = list(range(len(req["districts"])))
    if req["order"] == "sorted":
        order = sorted(order, key=lambda i: req["districts"][i]["district"])
    ranges = narrow_district_ranges(model["n_vars"], model["constraints"],
                                    model["district_members"], model["true_counts"],
                                    model["targets"], order=order)
    plans = [DistrictPlan(d["district"], tuple(d["streets"]), t, lo, hi)
             for d, t, (lo, hi) in zip(req["districts"], model["true_counts"], ranges)]
    final_constraints = list(model["constraints"])
    for members, (lo, hi) in zip(model["district_members"], ranges):
        final_constraints.append((members, lo, hi))
    feasible, masks = evaluate(model["n_vars"], final_constraints, model["targets"])
    if not feasible or any(masks[var] != 3 for var in model["targets"]):
        raise ServiceError(500, "briefing_planner_error", "Planned ranges failed the final check")
    explanations = {}
    for var in model["targets"]:
        street = model["canonical"][var][1]
        explanations[street] = {"needs_repair_possible": bool(masks[var] & 2),
                                 "no_repair_possible": bool(masks[var] & 1)}
    return {"plans": plans, "explanations": explanations, "model": model}


def bulletin_text(issue_no, cutoff_at, issuer, plans, reinspected):
    lines = [f"第{issue_no}期街道联合值班室简报｜截单时刻 {cutoff_at}｜签发人 {issuer}"]
    if reinspected:
        lines.append("本期公开复查街名：" + "、".join(reinspected))
    for position, plan in enumerate(plans, 1):
        streets = "、".join(plan.streets)
        if plan.exact:
            value = str(plan.lo)
        else:
            value = f"{plan.lo}{EN_DASH}{plan.hi}（上限 {plan.hi}）"
        lines.append(f"片区{position}「{plan.district}」（{streets}）待修街数：{value}")
    lines.append("注：范围为含真数的整数区间；精确数刊为单个整数。")
    return "\n".join(lines)


def public_view(issue, plans=None):
    districts = issue["districts"]
    if plans is not None:
        records = [plan.public_record(i + 1) for i, plan in enumerate(plans)]
        ranges = {plan.district: [plan.lo, plan.hi] for plan in plans}
        bulletin = bulletin_text(issue["issue_no"], issue["cutoff_at"], issue["issuer"],
                                 plans, issue["reinspected"])
    else:
        records = [{k: d[k] for k in ("position", "district", "streets", "lo", "hi")} |
                  {"exact": d["lo"] == d["hi"], "range": [d["lo"], d["hi"]],
                   "lower_bound": d["lo"], "upper_bound": d["hi"],
                   "range_text": str(d["lo"]) if d["lo"] == d["hi"]
                   else f"{d['lo']}{EN_DASH}{d['hi']}"}
                  for d in districts]
        ranges = {d["district"]: [d["lo"], d["hi"]] for d in districts}
        bulletin = bulletin_text(issue["issue_no"], issue["cutoff_at"], issue["issuer"],
                                 [DistrictPlan(d["district"], tuple(d["streets"]),
                                                d["true_count"], d["lo"], d["hi"])
                                  for d in districts], issue["reinspected"])
    return {"issue_no": issue["issue_no"], "issue_label": f"第{issue['issue_no']}期",
            "cutoff_at": issue["cutoff_at"], "issuer": issue["issuer"], "kind": issue["kind"],
            "reinspected": issue["reinspected"], "districts": records, "ranges": ranges,
            "bulletin": bulletin}


def resolve_current_states(db, req):
    version = req["inventory_version"]
    if req["states"] is not None:
        states = dict(req["states"])
        version = version or si.current_version(db)
        open_counts = {street: (1 if state else 0) for street, state in states.items()}
        return version, states, open_counts
    version = version or si.current_version(db)
    snap = si.snapshot_states(db, version)
    states = dict(snap["states"])
    open_counts = dict(snap["open_counts"])
    for district in req["districts"]:
        for street in district["streets"]:
            states.setdefault(street, 0)
            open_counts.setdefault(street, 0)
    for street in req["reinspected"]:
        states.setdefault(street, 0)
        open_counts.setdefault(street, 0)
    return version, states, open_counts


def issue_briefing(db, data):
    req = normalize_request(data)
    digest = _canonical_digest(req)
    key = req["signing_key"] or ("auto:" + digest[:24])

    existing = db.execute("SELECT * FROM briefing_issues WHERE signing_key=?", (key,)).fetchone()
    if existing is not None:
        if existing["digest"] != digest:
            raise ServiceError(409, "signing_key_conflict",
                               "Signing key was already used for a different briefing")
        history = load_history(db)
        issue = next(item for item in history if item["issue_no"] == existing["issue_no"])
        view = public_view(issue)
        view.update({"replayed": True, "signing_key": key,
                     "street_states": {s: v["state"] for s, v in issue["snapshot"].items()},
                     "true_counts": {d["district"]: d["true_count"] for d in issue["districts"]}})
        return view

    history = load_history(db)
    version, states, open_counts = resolve_current_states(db, req)
    planned = plan(req, history, states)
    plans = planned["plans"]

    issue_no = int(db.execute("SELECT COALESCE(MAX(issue_no), 0) + 1 AS n FROM briefing_issues")
                   .fetchone()["n"])
    db.execute("""
        INSERT INTO briefing_issues(issue_no, signing_key, cutoff_at, issuer, kind, reinspected,
                                    inventory_version, digest, note)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (issue_no, key, req["cutoff_at"], req["issuer"], req["kind"], encode(req["reinspected"]),
          version, digest, req["note"]))
    for position, district_plan in enumerate(plans, 1):
        db.execute("""
            INSERT INTO briefing_districts(issue_no, position, district, streets, true_count, lo, hi)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (issue_no, position, district_plan.district, encode(list(district_plan.streets)),
              district_plan.true_count, district_plan.lo, district_plan.hi))
    for street in sorted(set(states) | {s for d in req["districts"] for s in d["streets"]}
                         | set(req["reinspected"])):
        db.execute("""
            INSERT INTO briefing_street_snapshot(issue_no, street, state, open_anomalies)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(issue_no, street) DO UPDATE SET state=excluded.state,
                open_anomalies=excluded.open_anomalies
        """, (issue_no, street, int(states.get(street, 0)), int(open_counts.get(street, 0))))

    issue = load_history(db)[-1]
    view = public_view(issue, plans)
    view.update({"replayed": False, "signing_key": key, "inventory_version": version,
                 "street_states": dict(sorted(states.items())),
                 "open_anomaly_counts": dict(sorted(open_counts.items())),
                 "true_counts": {plan.district: plan.true_count for plan in plans},
                 "two_explanations": planned["explanations"]})
    return view


def plan_briefing(db, data):
    req = normalize_request(data)
    history = load_history(db)
    version, states, _ = resolve_current_states(db, req)
    planned = plan(req, history, states)
    return {"consistent": True, "inventory_version": version,
            "cutoff_at": req["cutoff_at"], "issuer": req["issuer"],
            "district_order": [d["district"] for d in req["districts"]],
            "planned": [plan.public_record(i + 1) for i, plan in enumerate(planned["plans"])],
            "ranges": {plan.district: [plan.lo, plan.hi] for plan in planned["plans"]},
            "two_explanations": planned["explanations"]}


def parse_issue_no(data):
    raw = si.pick(data, "issue_no", "issue_number", "issue_code", "number", "issue", "code",
                  "刊号", "期号", "编号")
    if raw is None:
        raise ValueError("issue_no is required")
    if isinstance(raw, int) and type(raw) is not bool:
        return number(raw, "issue_no", 1, 2**62)
    text_value = str(raw).strip()
    digits = "".join(ch for ch in text_value if ch.isdigit())
    if not digits:
        raise ValueError("issue_no must be an integer issue number")
    return number(int(digits), "issue_no", 1, 2**62)


def read_briefing(db, data, internal=False):
    issue_no = parse_issue_no(data)
    row = db.execute("SELECT * FROM briefing_issues WHERE issue_no=?", (issue_no,)).fetchone()
    if row is None:
        raise ServiceError(404, "briefing_unknown", f"No briefing issue numbered {issue_no}")
    history = load_history(db)
    issue = next(item for item in history if item["issue_no"] == issue_no)
    view = public_view(issue)
    if internal:
        view.update({"inventory_version": issue["inventory_version"],
                     "signing_key": issue["signing_key"], "digest": issue["digest"],
                     "note": issue["note"], "created_at": issue["created_at"],
                     "street_states": {s: v["state"] for s, v in issue["snapshot"].items()},
                     "open_anomaly_counts": {s: v["open_anomalies"]
                                             for s, v in issue["snapshot"].items()},
                     "true_counts": {d["district"]: d["true_count"] for d in issue["districts"]}})
    return view


def list_briefings(db, data):
    if not isinstance(data, dict):
        raise ValueError("Expected an object")
    limit = number(si.pick(data, "limit", "条数", default=25), "limit", 1, 100)
    rows = db.execute("SELECT issue_no FROM briefing_issues ORDER BY issue_no DESC LIMIT ?",
                      (limit,)).fetchall()
    history = {issue["issue_no"]: issue for issue in load_history(db)}
    issues = [public_view(history[row["issue_no"]]) for row in rows]
    return {"count": len(issues), "total_issues": len(history), "issues": issues}
