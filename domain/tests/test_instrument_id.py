"""InstrumentId asset-class discriminator (residual review Task 1)."""

from datetime import date

import pytest

from tradex_domain.enums import AssetClass
from tradex_domain.instruments import Equity
from tradex_domain.value_objects import InstrumentId


def test_factories_set_asset_class():
    assert InstrumentId.equity("NSE", "TCS").asset_class is AssetClass.EQUITY
    assert InstrumentId.index("NSE", "NIFTY").asset_class is AssetClass.INDEX
    assert InstrumentId.currency("NSE", "USDINR").asset_class is AssetClass.CURRENCY
    assert InstrumentId.commodity("MCX", "GOLD").asset_class is AssetClass.COMMODITY
    assert InstrumentId.future("NSE", "TCS", date(2026, 8, 27)).asset_class is AssetClass.FUTURE
    assert (
        InstrumentId.option("NSE", "TCS", date(2026, 8, 27), 3000, "CE").asset_class
        is AssetClass.OPTION
    )


def test_equity_and_index_carry_distinct_asset_class():
    # Same exchange+underlying with different asset classes must differ in the
    # advisory asset_class hint (used for provider-key tag generation), while
    # remaining equal as a registry key.
    assert InstrumentId.equity("NSE", "TCS").asset_class is AssetClass.EQUITY
    assert InstrumentId.index("NSE", "TCS").asset_class is AssetClass.INDEX
    assert InstrumentId.equity("NSE", "TCS") == InstrumentId.index("NSE", "TCS")


def test_parse_backfills_asset_class():
    assert InstrumentId.parse("NSE:TCS").asset_class is AssetClass.EQUITY
    assert InstrumentId.parse("NSE:TCS:20260827:3000:CE").asset_class is AssetClass.OPTION
    assert InstrumentId.parse("NSE:TCS:20260827:FUT").asset_class is AssetClass.FUTURE


# ---------------------------------------------------------------------------
# Symbol path-traversal validation (remediation task 4)
#
# A symbol is interpolated into filesystem paths (``symbol={symbol}`` Hive
# partitions, catalog directories) at several layers, so a traversal
# underlying must be rejected at the instrument choke point itself — every
# construction path (factories, ``parse``, ``Equity.of``) goes through
# ``InstrumentId.__post_init__``.
# ---------------------------------------------------------------------------

_TRAVERSAL_SYMBOLS = [
    "../../tmp/evil",
    "..",
    ".",
    "a/b",
    "a\\b",
    "..\\evil",
    "REL\x00IANCE",
    "",
    "   ",
]


@pytest.mark.parametrize("symbol", _TRAVERSAL_SYMBOLS)
def test_instrument_id_rejects_traversal_underlying(symbol):
    with pytest.raises(ValueError):
        InstrumentId.equity("NSE", symbol)


@pytest.mark.parametrize("symbol", _TRAVERSAL_SYMBOLS)
def test_equity_of_rejects_traversal_symbol(symbol):
    with pytest.raises(ValueError):
        Equity.of("NSE", symbol)


def test_instrument_id_parse_rejects_traversal_underlying():
    with pytest.raises(ValueError):
        InstrumentId.parse("NSE:../../tmp/evil")


# Legitimate characters that must keep working. Evidence: the universe CSVs
# under ``Dependencies/`` contain ``M&M``, ``M&MFIN``, ``ARE&M``, ``GVT&D``,
# ``J&KBANK`` (``&``), ``BAJAJ-AUTO``/``NAM-INDIA`` (``-``) and digit-leading
# ``3MINDIA``/``360ONE``; ``normalize_symbol``'s existing contract keeps the
# space in ``NIFTY 50`` (test_registry_consolidation); a dot *inside* a
# segment (``BRK.B``) is not a ``.``/``..`` segment and is not traversal.
_LEGIT_SYMBOLS = [
    "RELIANCE",
    "3MINDIA",
    "360ONE",
    "M&M",
    "M&MFIN",
    "ARE&M",
    "GVT&D",
    "J&KBANK",
    "BAJAJ-AUTO",
    "NAM-INDIA",
    "BRK.B",
    "NIFTY 50",
]


@pytest.mark.parametrize("symbol", _LEGIT_SYMBOLS)
def test_legitimate_symbols_still_accepted(symbol):
    assert InstrumentId.equity("NSE", symbol).underlying == symbol
    assert Equity.of("NSE", symbol).symbol == symbol
