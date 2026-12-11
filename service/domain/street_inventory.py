"""Street-level tactile-map material inspections and the inventory anomaly rollup.

The duty room keeps inspection sheets (巡检单) and internal anomaly totals here.
A sheet is immutable once accepted; repeating the same sheet is a replay and
never changes the counts.  The summary always reports the *whole* inventory
version's open anomalies -- narrowing the view to one street (or to the most
recent street) only changes the per-street detail, never the grand total.
"""
import json
import re

from ..codec import encode, payload_hash
from ..errors import ServiceError
from . import inventory as fields

# Street and anomaly identifiers may be Chinese names (北街、甲…) or the
# project's usual ASCII stable tokens.
STREET_ID = re.compile(r"^[\w][\w.\-]{0,39}\Z", re.UNICODE)
LONG_ID = re.compile(r"^[\w][\w.\-:]{0,127}\Z", re.UNICODE)
DEFAULT_RULE = "material_reconciliation"


def stable_id(value, name, pattern=LONG_ID, limit=128):
    if not isinstance(value, str) or pattern.fullmatch(value) is None or len(value) > limit:
        raise ValueError(f"{name} needs a short stable identifier")
    return value


def street_id(value, name="street"):
    if not isinstance(value, str) or STREET_ID.fullmatch(value) is None:
        raise ValueError(f"{name} must be a 1–40 character street identifier")
    return value.strip()


def optional_text(value, name, limit=180):
    if value is None:
        return None
    if not isinstance(value, str) or not 1 <= len(value) <= limit or not value.strip():
        raise ValueError(f"{name} requires 1–{limit} characters of text")
    return value.strip()


def pick(data, *names, default=None):
    """Read the first present alias, tolerating the narrative's field names."""
    for name in names:
        if name in data and data[name] is not None:
            return data[name]
    return default


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS street_forms (
            received_seq INTEGER PRIMARY KEY AUTOINCREMENT,
            form_id TEXT NOT NULL UNIQUE,
            street TEXT NOT NULL,
            inventory_version INTEGER NOT NULL,
            revision INTEGER NOT NULL,
            observed_at INTEGER NOT NULL,
            inspector TEXT,
            payload TEXT NOT NULL,
            digest TEXT NOT NULL,
            UNIQUE(street, revision)
        )
    """)
    db.execute("""
        CREATE INDEX IF NOT EXISTS street_forms_version
            ON street_forms(inventory_version, street, revision)
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS street_anomalies (
            inventory_version INTEGER NOT NULL,
            anomaly_id TEXT NOT NULL,
            street TEXT NOT NULL,
            rule TEXT NOT NULL,
            subject TEXT NOT NULL,
            residual INTEGER NOT NULL,
            evidence TEXT NOT NULL,
            first_form_id TEXT NOT NULL,
            last_form_id TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open',
            PRIMARY KEY(inventory_version, anomaly_id)
        )
    """)
    db.execute("""
        CREATE INDEX IF NOT EXISTS street_anomalies_open
            ON street_anomalies(inventory_version, status, street)
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS street_inventory_versions (
            version INTEGER PRIMARY KEY,
            label TEXT NOT NULL,
            activated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)


def current_version(db):
    row = db.execute("SELECT COALESCE(MAX(inventory_version), 1) AS version FROM street_forms").fetchone()
    return int(row["version"])


def resolve_version(db, data):
    raw = pick(data, "inventory_version", "version", "库存版本")
    if raw is None:
        return current_version(db)
    return fields.number(raw, "inventory_version", 1, 2**62)


def normalize_anomaly(value, offset):
    if not isinstance(value, dict):
        raise ValueError(f"anomalies[{offset}] must be an object")
    aid = stable_id(pick(value, "anomaly_id", "id", "case_id", "异常编号", "编号") or "",
                    f"anomalies[{offset}].anomaly_id")
    rule = stable_id(pick(value, "rule", "kind", "type", "规则", "类型", default=DEFAULT_RULE),
                     f"anomalies[{offset}].rule")
    subject = optional_text(pick(value, "subject", "object", "tile", "target", "对象", "位置"),
                           f"anomalies[{offset}].subject", 120) or aid
    residual = pick(value, "residual", "count", "cases", "数量", "宗数", default=1)
    if type(residual) is not int or not 0 <= residual <= 10**6:
        raise ValueError(f"anomalies[{offset}].residual must be a non-negative integer")
    evidence = pick(value, "evidence", "detail", "details", "证据", "详情", default={})
    if not isinstance(evidence, dict):
        raise ValueError(f"anomalies[{offset}].evidence must be an object")
    # Ensure the evidence is JSON-serializable under the service codec.
    encode(evidence)
    return {"anomaly_id": aid, "rule": rule, "subject": subject,
            "residual": residual, "evidence": evidence}


def normalize_form(data):
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object")
    form_id = stable_id(pick(data, "form_id", "sheet_id", "inspection_id", "id",
                             "巡检单号", "单据号", "编号") or "",
                         "form_id")
    street = street_id(pick(data, "street", "street_id", "road", "street_name",
                            "街", "街道", "街名") or "", "street")
    version_raw = pick(data, "inventory_version", "version", "库存版本")
    version = 1 if version_raw is None else fields.number(version_raw, "inventory_version", 1, 2**62)
    revision_raw = pick(data, "revision", "seq", "sequence", "版本号", "序号")
    revision = (fields.number(revision_raw, "revision", 1, 2**62)
                 if revision_raw is not None else None)
    at_raw = pick(data, "observed_at", "cutoff_at", "at", "inspected_at", "timestamp",
                  "观测时间", "检查时间", "巡检时间")
    observed_at = fields.timestamp(at_raw if at_raw is not None else 0, "observed_at")
    inspector = optional_text(pick(data, "inspector", "operator", "officer", "by",
                                   "检查员", "值班员", "巡检员"),
                              "inspector", 80)
    raw_anomalies = pick(data, "anomalies", "findings", "items", "cases",
                         "异常", "异常列表", "材质异常", "问题", default=[])
    if not isinstance(raw_anomalies, list) or not 0 <= len(raw_anomalies) <= 200:
        raise ValueError("anomalies must be an array of at most 200 records")
    anomalies = [normalize_anomaly(row, index) for index, row in enumerate(raw_anomalies)]
    resolved_raw = pick(data, "resolved_anomaly_ids", "closed_anomaly_ids", "resolved",
                        "closed", "已闭合", "已修复", "闭合异常", default=[])
    if not isinstance(resolved_raw, list) or not len(resolved_raw) <= 200:
        raise ValueError("resolved_anomaly_ids must be an array of at most 200 identifiers")
    resolved = [stable_id(item, "resolved_anomaly_ids") for item in resolved_raw]
    if len(set(resolved)) != len(resolved):
        raise ValueError("Duplicate resolved anomaly identifiers")
    note = optional_text(pick(data, "note", "remark", "memo", "备注"), "note", 180)
    return {"form_id": form_id, "street": street, "inventory_version": version,
            "revision": revision, "observed_at": observed_at, "inspector": inspector,
            "anomalies": anomalies, "resolved": resolved, "note": note}


def street_open_count(db, version, street):
    row = db.execute(
        "SELECT COUNT(*) AS n FROM street_anomalies WHERE inventory_version=? AND street=? AND status='open'",
        (version, street)).fetchone()
    return int(row["n"])


def submit_form(db, data):
    form = normalize_form(data)
    digest = payload_hash({"anomalies": form["anomalies"], "resolved": form["resolved"],
                           "street": form["street"], "observed_at": form["observed_at"]})
    previous = db.execute("SELECT * FROM street_forms WHERE form_id=?", (form["form_id"],)).fetchone()
    if previous is not None:
        if previous["digest"] != digest:
            raise ServiceError(409, "form_conflict",
                               f"Form identifier {form['form_id']} was already used with different content")
        return form_receipt(db, previous, replayed=True)

    revision = form["revision"]
    if revision is None:
        row = db.execute(
            "SELECT COALESCE(MAX(revision), 0) AS rev FROM street_forms WHERE street=? AND inventory_version=?",
            (form["street"], form["inventory_version"])).fetchone()
        revision = int(row["rev"]) + 1
    same_revision = db.execute(
        "SELECT form_id, digest FROM street_forms WHERE street=? AND inventory_version=? AND revision=?",
        (form["street"], form["inventory_version"], revision)).fetchone()
    if same_revision is not None:
        if same_revision["digest"] == digest:
            old = db.execute("SELECT * FROM street_forms WHERE form_id=?",
                             (same_revision["form_id"],)).fetchone()
            return form_receipt(db, old, replayed=True)
        raise ServiceError(409, "form_revision_conflict",
                           f"Street {form['street']} already has revision {revision} with different content")

    payload = encode({"anomalies": form["anomalies"], "resolved": form["resolved"],
                      "inspector": form["inspector"], "note": form["note"]})
    db.execute("""
        INSERT INTO street_forms(form_id, street, inventory_version, revision, observed_at,
                                 inspector, payload, digest)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, (form["form_id"], form["street"], form["inventory_version"], revision,
          form["observed_at"], form["inspector"], payload, digest))

    for item in form["anomalies"]:
        db.execute("""
            INSERT INTO street_anomalies(inventory_version, anomaly_id, street, rule, subject,
                                         residual, evidence, first_form_id, last_form_id, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'open')
            ON CONFLICT(inventory_version, anomaly_id) DO UPDATE SET
                street=excluded.street, rule=excluded.rule, subject=excluded.subject,
                residual=excluded.residual, evidence=excluded.evidence,
                last_form_id=excluded.last_form_id, status='open'
        """, (form["inventory_version"], item["anomaly_id"], form["street"], item["rule"],
              item["subject"], item["residual"], encode(item["evidence"]),
              form["form_id"], form["form_id"]))
    resolved_count = 0
    for anomaly_id in form["resolved"]:
        cursor = db.execute("""
            UPDATE street_anomalies SET status='closed', last_form_id=?
            WHERE inventory_version=? AND anomaly_id=? AND status='open'
        """, (form["form_id"], form["inventory_version"], anomaly_id))
        resolved_count += cursor.rowcount

    db.execute("INSERT OR IGNORE INTO street_inventory_versions(version, label) VALUES (?, ?)",
               (form["inventory_version"], f"street-inventory-v{form['inventory_version']}"))
    open_count = street_open_count(db, form["inventory_version"], form["street"])
    return {"form_id": form["form_id"], "street": form["street"],
            "inventory_version": form["inventory_version"], "revision": revision,
            "accepted_anomalies": len(form["anomalies"]), "resolved_anomalies": resolved_count,
            "street_open_anomalies": open_count, "needs_repair": open_count > 0,
            "digest": digest, "replayed": False}


def form_receipt(db, row, replayed):
    payload = json.loads(row["payload"])
    open_count = street_open_count(db, row["inventory_version"], row["street"])
    return {"form_id": row["form_id"], "street": row["street"],
            "inventory_version": row["inventory_version"], "revision": row["revision"],
            "accepted_anomalies": len(payload.get("anomalies", [])),
            "resolved_anomalies": len(payload.get("resolved", [])),
            "street_open_anomalies": open_count, "needs_repair": open_count > 0,
            "digest": row["digest"], "replayed": replayed}


def latest_forms(db, version):
    """One row per street: its highest-revision sheet in the inventory version."""
    rows = db.execute("""
        SELECT f.* FROM street_forms f
        JOIN (
            SELECT street, MAX(revision) AS revision FROM street_forms
            WHERE inventory_version=? GROUP BY street
        ) latest ON latest.street=f.street AND latest.revision=f.revision
        WHERE f.inventory_version=?
        ORDER BY f.received_seq
    """, (version, version)).fetchall()
    return [dict(row) for row in rows]


def snapshot_states(db, version):
    """Return each known street's cutoff state derived from committed sheets.

    State 1 = 待修 (at least one open material anomaly), 0 = 无须维修.
    Every street that handed in a sheet is recorded, including clean streets.
    """
    states, counts, forms = {}, {}, {}
    for row in latest_forms(db, version):
        street = row["street"]
        count = street_open_count(db, version, street)
        counts[street] = count
        states[street] = 1 if count > 0 else 0
        forms[street] = {"form_id": row["form_id"], "revision": row["revision"],
                         "observed_at": row["observed_at"]}
    return {"version": version, "states": states, "open_counts": counts, "forms": forms}


def summary(db, data):
    if not isinstance(data, dict):
        raise ValueError("Expected an object")
    version = resolve_version(db, data)
    limit = fields.number(pick(data, "limit", "limit_count", "条数", default=200),
                          "limit", 1, 500)
    street_filter = pick(data, "street", "street_id", "road", "街", "街道", "街名")
    if street_filter is not None:
        street_filter = street_id(street_filter, "street")
    include_closed = bool(pick(data, "include_closed", "含已闭合", default=False))

    where = "inventory_version=?"
    params = [version]
    if not include_closed:
        where += " AND status='open'"

    anomaly_rows = db.execute(f"""
        SELECT anomaly_id, street, rule, subject, residual, evidence, status,
               first_form_id, last_form_id
        FROM street_anomalies WHERE {where}
        ORDER BY street, anomaly_id
    """, params).fetchall()
    anomalies = []
    per_street = {}
    for row in anomaly_rows:
        item = dict(row)
        item["evidence"] = json.loads(row["evidence"])
        anomalies.append(item)
        bucket = per_street.setdefault(row["street"], {"open_anomalies": 0, "anomaly_ids": []})
        if row["status"] == "open":
            bucket["open_anomalies"] += 1
        bucket["anomaly_ids"].append(row["anomaly_id"])

    streets = []
    for row in latest_forms(db, version):
        street = row["street"]
        bucket = per_street.get(street, {"open_anomalies": 0})
        open_count = street_open_count(db, version, street)
        streets.append({"street": street, "open_anomalies": open_count,
                        "needs_repair": open_count > 0,
                        "latest_form_id": row["form_id"], "latest_revision": row["revision"],
                        "observed_at": row["observed_at"]})
    streets.sort(key=lambda entry: (-entry["open_anomalies"], entry["street"]))

    open_total = sum(entry["open_anomalies"] for entry in streets)
    if include_closed:
        open_total = db.execute(
            "SELECT COUNT(*) AS n FROM street_anomalies WHERE inventory_version=? AND status='open'",
            (version,)).fetchone()["n"]

    scoped = None
    if street_filter is not None:
        match = next((entry for entry in streets if entry["street"] == street_filter), None)
        scoped = {"street": street_filter,
                  "open_anomalies": match["open_anomalies"] if match else 0,
                  "needs_repair": bool(match and match["needs_repair"]),
                  "known": match is not None}

    visible_anomalies = anomalies
    if street_filter is not None:
        visible_anomalies = [item for item in anomalies if item["street"] == street_filter]
    total_matching = len(visible_anomalies)
    page = visible_anomalies[:limit]

    return {
        "inventory_version": version,
        # The internal grand total is always inventory-wide, even when the
        # caller is looking at a single / the most recent street.
        "total_open_anomalies": int(open_total),
        "total_open_cases": int(open_total),
        "street_count": len(streets),
        "streets_with_repair": sum(1 for entry in streets if entry["needs_repair"]),
        "scope_street": street_filter,
        "street_scope": scoped,
        "streets": streets,
        "anomalies": page,
        "anomaly_count_total": total_matching,
        "anomaly_count_returned": len(page),
        "limit": limit,
    }


def street_states_action(db, data):
    if not isinstance(data, dict):
        raise ValueError("Expected an object")
    version = resolve_version(db, data)
    snap = snapshot_states(db, version)
    return {"inventory_version": version, "streets": [
        {"street": street, "state": snap["states"][street],
         "state_label": "待修" if snap["states"][street] else "无须维修",
         "open_anomalies": snap["open_counts"][street], **snap["forms"][street]}
        for street in sorted(snap["states"])
    ]}
