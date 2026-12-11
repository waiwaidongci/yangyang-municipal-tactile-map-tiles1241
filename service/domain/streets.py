"""Street duty-room facade.

The concrete persistence and solver live in :mod:`service.domain.street_inventory`
and :mod:`service.domain.briefing`.  This module re-exports the stable entry
points for callers that import the street workflow as a single module.
"""
from . import briefing, street_inventory as inventory
from .briefing import (
    DistrictPlan,
    evaluate,
    load_history,
    narrow_district_ranges,
    normalize_request,
    plan,
    plan_briefing,
    public_view,
    read_briefing,
    list_briefings,
    issue_briefing,
    solve_same_cutoff,
)

configure = briefing.configure

submit_inspection_form = inventory.submit_form
record_inspection = inventory.submit_form
submit_street_inspection = inventory.submit_form
inventory_summary = inventory.summary
street_inventory_summary = inventory.summary
anomaly_summary = inventory.summary
street_states = inventory.street_states_action
snapshot_states = inventory.snapshot_states

__all__ = [
    "briefing", "inventory", "DistrictPlan", "evaluate", "load_history",
    "narrow_district_ranges", "normalize_request", "plan", "plan_briefing",
    "public_view", "read_briefing", "list_briefings", "issue_briefing",
    "solve_same_cutoff", "configure", "submit_inspection_form",
    "record_inspection", "submit_street_inspection", "inventory_summary",
    "street_inventory_summary", "anomaly_summary", "street_states",
    "snapshot_states",
]
