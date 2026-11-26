from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from tradex_domain.fundamentals import (
    PHASE1_FIELDS,
    FundamentalsProvider,
    FundamentalsSnapshot,
)
from tradex_domain.value_objects import InstrumentId


def _iid() -> InstrumentId:
    return InstrumentId.equity("NSE", "RELIANCE")


def test_snapshot_defaults_are_none_and_frozen():
    snap = FundamentalsSnapshot(_iid(), date(2026, 11, 26), "yahoo")
    assert snap.float_shares is None
    assert snap.face_value is None
    with pytest.raises(Exception):
        snap.source = "nse"  # type: ignore[misc]


def test_snapshot_rejects_non_int_shares():
    with pytest.raises(TypeError):
        FundamentalsSnapshot(_iid(), date(2026, 11, 26), "nse", float_shares="66")


def test_snapshot_coerces_face_value_to_decimal():
    snap = FundamentalsSnapshot(_iid(), date(2026, 11, 26), "nse", face_value="10")
    assert snap.face_value == Decimal("10")


def test_snapshot_to_dict_omits_none_fields():
    snap = FundamentalsSnapshot(_iid(), date(2026, 11, 26), "nse", float_shares=1000)
    payload = snap.to_dict()
    assert payload["instrument_id"] == "NSE:RELIANCE"
    assert payload["as_of"] == "2026-11-26"
    assert payload["float_shares"] == 1000
    assert "sector" not in payload


def test_phase1_fields_constant():
    assert PHASE1_FIELDS == (
        "float_shares",
        "shares_outstanding",
        "face_value",
        "sector",
        "industry",
        "isin",
    )


def test_provider_protocol_is_structural():
    class Fake:
        name = "fake"

        def supports(self, capability: str) -> bool:
            return capability == "float_shares"

        def fetch(self, ids):
            return [FundamentalsSnapshot(i, date(2026, 11, 26), "fake") for i in ids]

    # Structural typing: Fake satisfies the Protocol without declaring it.
    provider: FundamentalsProvider = Fake()
    assert provider.supports("float_shares") is True
    assert len(provider.fetch([_iid()])) == 1
