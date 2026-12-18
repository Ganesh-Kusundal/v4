"""Severity policy derived from reconciliation observations."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from tradex_execution.reconciliation import DriftItem

FUNDS_DRIFT_THRESHOLD_INR = Decimal("1")
BOOT_REFUSING_SEVERITIES: frozenset[str] = frozenset({"HIGH", "CRITICAL"})
SEVERITIES: tuple[str, ...] = ("LOW", "HIGH", "CRITICAL")


class DriftKind(StrEnum):
    POSITION = "position"
    ORDER = "order"
    FUNDS = "funds"


@dataclass(frozen=True, slots=True)
class DriftFact:
    kind: DriftKind
    quantity_mismatch: bool = False
    status_mismatch: bool = False
    funds_difference: Decimal = Decimal("0")
    venue_read_missing: bool = False


def derive_severity(fact: DriftFact) -> str:
    if fact.venue_read_missing:
        return "CRITICAL"
    if fact.quantity_mismatch or fact.status_mismatch:
        return "HIGH"
    if fact.kind is DriftKind.FUNDS and fact.funds_difference > FUNDS_DRIFT_THRESHOLD_INR:
        return "HIGH"
    return "LOW"


def refuses_boot(severity: str) -> bool:
    return severity in BOOT_REFUSING_SEVERITIES


def severity_totals(facts: Iterable[DriftFact]) -> dict[str, int]:
    totals = dict.fromkeys(SEVERITIES, 0)
    for fact in facts:
        totals[derive_severity(fact)] += 1
    return totals


def facts_from_drift_item(item: DriftItem) -> DriftFact:
    reason = (item.reason or "").lower()
    kind = DriftKind.ORDER if "order" in item.kind else (
        DriftKind.FUNDS if "funds" in item.kind else DriftKind.POSITION
    )
    venue_missing = "missing" in reason
    quantity_mismatch = "quantity mismatch" in reason or item.diff != Decimal("0")
    status_mismatch = "status" in reason
    funds_difference = _funds_difference(item) if kind is DriftKind.FUNDS else Decimal("0")
    return DriftFact(
        kind=kind,
        quantity_mismatch=quantity_mismatch,
        status_mismatch=status_mismatch,
        funds_difference=funds_difference,
        venue_read_missing=venue_missing,
    )


def _funds_difference(item: DriftItem) -> Decimal:
    local, remote = item.local, item.remote
    for attribute in ("balance", "equity"):
        left = getattr(local, attribute, None)
        right = getattr(remote, attribute, None)
        left_amount = getattr(left, "amount", None)
        right_amount = getattr(right, "amount", None)
        if left_amount is not None and right_amount is not None:
            return abs(Decimal(str(left_amount)) - Decimal(str(right_amount)))
    return Decimal("0")


def drift_facts(items: Sequence[DriftItem]) -> list[DriftFact]:
    return [facts_from_drift_item(item) for item in items]
