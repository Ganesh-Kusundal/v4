from decimal import Decimal

import pytest
from tradex_execution.reconciliation import DriftItem, DriftSeverity


@pytest.mark.parametrize("values, severity", [
    ({}, "LOW"),
    ({"quantity_mismatch": True}, "HIGH"),
    ({"status_mismatch": True}, "HIGH"),
    ({"venue_read_missing": True}, "CRITICAL"),
    ({"venue_read_missing": True, "quantity_mismatch": True}, "CRITICAL"),
    ({"funds_difference": Decimal("0.99")}, "LOW"),
    ({"funds_difference": Decimal("1")}, "LOW"),
    ({"funds_difference": Decimal("1.01")}, "HIGH"),
])
def test_application_derives_severity_from_observations(values, severity):
    from tradex_application.safety import DriftFact, DriftKind, derive_severity, refuses_boot

    fact = DriftFact(kind=DriftKind.FUNDS, **values)
    assert derive_severity(fact) == severity
    assert refuses_boot(severity) == (severity in {"HIGH", "CRITICAL"})
    assert not hasattr(fact, "severity")


def test_application_counts_translated_facts_not_stored_severities():
    from tradex_application.safety import drift_facts, severity_totals

    items = [
        DriftItem(kind="order", severity=DriftSeverity.LOW, reason="status lag"),
        DriftItem(kind="order", severity=DriftSeverity.HIGH, reason="missing broker order"),
        DriftItem(symbol="NSE:RELIANCE", diff=Decimal("0")),
    ]
    assert severity_totals(drift_facts(items)) == {"LOW": 1, "HIGH": 1, "CRITICAL": 1}
    assert severity_totals([]) == {"LOW": 0, "HIGH": 0, "CRITICAL": 0}
