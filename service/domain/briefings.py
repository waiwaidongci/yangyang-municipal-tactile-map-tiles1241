"""Alias module for the joint duty-room briefing subsystem."""
from .briefing import (
    DistrictPlan,
    configure,
    evaluate,
    issue_briefing as issue_bulletin,
    list_briefings as list_bulletins,
    plan_briefing as plan_bulletin,
    public_view as bulletin_view,
    read_briefing as read_bulletin,
    solve_same_cutoff,
)

__all__ = ["DistrictPlan", "configure", "evaluate", "issue_bulletin",
           "list_bulletins", "plan_bulletin", "bulletin_view", "read_bulletin",
           "solve_same_cutoff"]
