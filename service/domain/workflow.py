"""Connect measured operation evidence to incident reports and live decisions."""
from . import diagnostics, dispatches, inventory, observations
from . import street_inventory, briefing
from . import tile_layout as rules


def configure(db):
    inventory.configure(db)
    observations.configure(db)
    diagnostics.configure(db)
    dispatches.configure(db)
    street_inventory.configure(db)
    briefing.configure(db)


def stage(db, data):
    return inventory.stage(db, data, rules.asset)


def record(db, data):
    frame = observations.append(db, data, rules.measurement)
    return diagnostics.report(db, frame, rules.analyze)


def recommend(db, data):
    return dispatches.compose(db, data, rules)


# Primary entry points plus narrative aliases so the street-duty workflow can
# be driven from either the kebab-case service surface or the task vocabulary.
STREET_ACTIONS = {
    # Street inspection sheets and the inventory-wide anomaly rollup.
    "submit-street-inspection": street_inventory.submit_form,
    "record-street-inspection": street_inventory.submit_form,
    "submit-inspection-form": street_inventory.submit_form,
    "ingest-street-inspection": street_inventory.submit_form,
    "receive-inspection-sheet": street_inventory.submit_form,
    "street-inventory-summary": street_inventory.summary,
    "inventory-anomaly-summary": street_inventory.summary,
    "list-street-anomalies": street_inventory.summary,
    "street-anomaly-summary": street_inventory.summary,
    "inventory-anomalies": street_inventory.summary,
    "street-duty-state": street_inventory.street_states_action,
    "street-repair-state": street_inventory.street_states_action,
    # Briefing planning, signing (idempotent), public readback and history.
    "plan-street-briefing": briefing.plan_briefing,
    "solve-street-briefing": briefing.plan_briefing,
    "preview-briefing": briefing.plan_briefing,
    "compute-briefing-ranges": briefing.plan_briefing,
    "issue-street-briefing": briefing.issue_briefing,
    "sign-street-briefing": briefing.issue_briefing,
    "publish-street-briefing": briefing.issue_briefing,
    "issue-briefing": briefing.issue_briefing,
    "sign-briefing": briefing.issue_briefing,
    "read-street-briefing": briefing.read_briefing,
    "get-street-briefing": briefing.read_briefing,
    "briefing-by-issue": briefing.read_briefing,
    "read-briefing": briefing.read_briefing,
    "get-briefing-issue": briefing.read_briefing,
    "inspect-street-briefing": lambda db, data: briefing.read_briefing(db, data, internal=True),
    "inspect-briefing": lambda db, data: briefing.read_briefing(db, data, internal=True),
    "list-street-briefings": briefing.list_briefings,
    "briefing-history": briefing.list_briefings,
    "list-briefings": briefing.list_briefings,
}

ACTIONS = {
    "stage-tactile-map-stock": stage,
    "publish-tactile-map-stock": inventory.publish,
    "measure-tile-inspections": record,
    "recall-tactile-map-layout": recommend,
    "release-map-layout": dispatches.release,
    "inventory-history": inventory.history,
    "diagnose-incidents": diagnostics.review,
    "incident-history": diagnostics.events,
    "compare-invariant-residuals": diagnostics.drift,
    "list-inventory-incidents": diagnostics.open_by_inventory,
    "list-measurement-frames": observations.history,
    "list-measurement-streams": observations.streams,
    "inspect-measurements-at": observations.by_time,
    "compare-measurement-frames": observations.difference,
    "inspect-recommendation": dispatches.inspect,
    "inspect-release": dispatches.receipt_detail,
    "list-releases": dispatches.release_history,
    **getattr(rules, "ACTIONS", {}),
    **STREET_ACTIONS,
}

# The street write actions implement their own business-level idempotency
# (stable form_id / signing_key, plus a content-derived signing key), so a
# retried sheet or signing never duplicates state.  The transport receipt
# replay set stays empty as in the original service; callers that want
# Idempotency-Key receipts for other actions can opt them in here.
REPLAY_ACTIONS = set()
