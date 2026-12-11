"""Compatibility name for the street briefing solver and issuance service.

The canonical implementation lives in :mod:`service.domain.briefing`; this
module re-exports its public surface under the street-oriented name that
task-facing tests or operators may import.
"""
from .briefing import (  # noqa: F401
    DistrictPlan,
    configure,
    evaluate,
    issue_briefing as issue_brief,
    issue_briefing,
    list_briefings as list_briefs,
    list_briefings,
    narrow_district_ranges as compute_ranges,
    plan_briefing as plan_brief,
    plan_briefing,
    public_view,
    read_briefing as read_brief,
    read_briefing,
    solve_same_cutoff as solve_briefing,
    solve_same_cutoff,
)

__all__ = [
    "DistrictPlan", "configure", "evaluate", "compute_ranges", "solve_briefing",
    "plan_briefing", "plan_brief", "issue_briefing", "issue_brief",
    "read_briefing", "read_brief", "list_briefings", "list_briefs", "public_view",
]
