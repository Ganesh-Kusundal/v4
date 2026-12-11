"""Workspace projection rules (port of ``hydrateIntradayWorkspace`` status logic)."""

from __future__ import annotations


def reconcile_status(status: str, *, auto_rejected: bool, all_passed: bool) -> str:
    """Candidate status after gates are re-evaluated on hydration.

    D11: an ``ACTIVE_TRADE`` is never demoted here. The Node version demoted it to
    RAW (or REJECTED) when gates no longer passed, which silently orphaned a live
    position on reload; gate failures on an active trade belong to a risk action,
    not to a display refresh.
    """
    if status == "ACTIVE_TRADE":
        return status
    if auto_rejected:
        return "REJECTED"
    if not all_passed and status == "FINAL_WATCHLIST":
        return "RAW"
    if status == "REJECTED":
        return "RAW"
    return status
