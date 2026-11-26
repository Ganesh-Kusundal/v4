from __future__ import annotations

from datetime import date, datetime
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


def test_snapshot_rejects_bool_shares():
    # bool is a subclass of int; it must not leak through to the wire form.
    with pytest.raises(TypeError):
        FundamentalsSnapshot(_iid(), date(2026, 11, 26), "nse", float_shares=True)
    with pytest.raises(TypeError):
        FundamentalsSnapshot(_iid(), date(2026, 11, 26), "nse", shares_outstanding=False)


def test_snapshot_rejects_datetime_as_of():
    # datetime is a subclass of date; a timestamp would reach isoformat() raw.
    with pytest.raises(TypeError):
        FundamentalsSnapshot(_iid(), datetime(2026, 11, 26, 9, 30), "nse")


def test_snapshot_rejects_non_date_as_of():
    with pytest.raises(TypeError):
        FundamentalsSnapshot(_iid(), "2026-11-26", "nse")  # type: ignore[arg-type]


def test_snapshot_requires_instrument_id():
    with pytest.raises(TypeError):
        FundamentalsSnapshot("NSE:RELIANCE", date(2026, 11, 26), "nse")  # type: ignore[arg-type]


def test_snapshot_coerces_face_value_to_decimal():
    snap = FundamentalsSnapshot(_iid(), date(2026, 11, 26), "nse", face_value="10")
    assert snap.face_value == Decimal("10")


def test_snapshot_rejects_invalid_face_value_string():
    with pytest.raises(ValueError, match="face_value is not a valid decimal"):
        FundamentalsSnapshot(_iid(), date(2026, 11, 26), "nse", face_value="ten")


def test_snapshot_rejects_non_str_sector():
    with pytest.raises(TypeError):
        FundamentalsSnapshot(_iid(), date(2026, 11, 26), "nse", sector=12)


def test_snapshot_to_dict_omits_none_fields():
    snap = FundamentalsSnapshot(_iid(), date(2026, 11, 26), "nse", float_shares=1000)
    payload = snap.to_dict()
    assert payload["instrument_id"] == "NSE:RELIANCE"
    assert payload["as_of"] == "2026-11-26"
    assert payload["float_shares"] == 1000
    assert "sector" not in payload


def test_snapshot_to_dict_fully_populated():
    snap = FundamentalsSnapshot(
        _iid(),
        date(2026, 11, 26),
        "nse",
        float_shares=1000,
        shares_outstanding=2000,
        face_value="10.00",
        sector="Energy",
        industry="Refineries",
        isin="INE002A01018",
    )
    assert snap.to_dict() == {
        "instrument_id": "NSE:RELIANCE",
        "as_of": "2026-11-26",
        "source": "nse",
        "float_shares": 1000,
        "shares_outstanding": 2000,
        "face_value": "10.00",  # serialized as string
        "sector": "Energy",
        "industry": "Refineries",
        "isin": "INE002A01018",
    }


def test_phase1_fields_constant():
    assert PHASE1_FIELDS == (
        "float_shares",
        "shares_outstanding",
        "face_value",
        "sector",
        "industry",
        "isin",
    )


def test_provider_protocol_is_structural_and_runtime_checkable():
    class Fake:
        name = "fake"

        def supports(self, capability: str) -> bool:
            return capability == "float_shares"

        def fetch(self, ids):
            return [FundamentalsSnapshot(i, date(2026, 11, 26), "fake") for i in ids]

    class MissingSupport:
        name = "broken"

        def fetch(self, ids):
            return []

    # runtime_checkable: isinstance actually enforces the contract at runtime.
    assert isinstance(Fake(), FundamentalsProvider)
    assert not isinstance(MissingSupport(), FundamentalsProvider)

    # Structural typing: Fake satisfies the Protocol without declaring it.
    provider: FundamentalsProvider = Fake()
    assert provider.supports("float_shares") is True
    assert len(provider.fetch([_iid()])) == 1
