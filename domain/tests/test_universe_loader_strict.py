"""Task 20 item 6: loaders fail loud instead of failing silent.

- ``_parse_bool`` returned False for ANY unrecognised value, so a typo
  (``TRADEX_KILL_SWITCH=flase``) silently turned the kill switch off and
  fees off. Unrecognised values must raise at boot.
- The universe CSV loader accepted a BOM-prefixed export only by
  KeyError-ing on ``Symbol``, silently produced an empty universe when
  the Series column was renamed, accepted blank symbols (``symbol=``
  partition), and let duplicate symbols collide last-wins downstream.
"""

from __future__ import annotations

import pytest
from tradex_config.env import _parse_bool, from_env

from tradex_domain.universe import load_universe

_HEADER = "Company Name,Industry,Symbol,Series,ISIN Code\n"


def _write(tmp_path, body: str) -> None:
    (tmp_path / "nifty50_list.csv").write_text(body, encoding="utf-8")


# ---------------------------------------------------------------------------
# _parse_bool
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["flase", "tru", "enabled", "anything", ""])
def test_parse_bool_rejects_unrecognised_values(value: str) -> None:
    with pytest.raises(ValueError):
        _parse_bool(value)


@pytest.mark.parametrize("value", ["0", "false", "False", "no", "off", "  OFF  "])
def test_parse_bool_recognised_false_values(value: str) -> None:
    assert _parse_bool(value) is False


def test_from_env_kill_switch_typo_raises(monkeypatch) -> None:
    monkeypatch.setenv("TRADEX_KILL_SWITCH", "flase")
    with pytest.raises(ValueError):
        from_env()


# ---------------------------------------------------------------------------
# Universe CSV
# ---------------------------------------------------------------------------


def test_bom_prefixed_csv_with_symbol_first_loads(tmp_path) -> None:
    body = "Symbol,Series,ISIN Code\nRELIANCE,EQ,INE002A01018\n"
    (tmp_path / "nifty50_list.csv").write_bytes(body.encode("utf-8-sig"))
    insts = load_universe("nifty50", csv_dir=tmp_path)
    assert [i.symbol for i in insts] == ["RELIANCE"]


def test_missing_series_header_raises_listing_it(tmp_path) -> None:
    _write(tmp_path, "Company Name,Symbol,ISIN Code\nFoo,FOO,INE000A01011\n")
    with pytest.raises(ValueError, match="Series"):
        load_universe("nifty50", csv_dir=tmp_path)


def test_missing_symbol_header_raises_listing_it(tmp_path) -> None:
    _write(tmp_path, "Company Name,Series,ISIN Code\nFoo,EQ,INE000A01011\n")
    with pytest.raises(ValueError, match="Symbol"):
        load_universe("nifty50", csv_dir=tmp_path)


def test_blank_symbol_on_cash_row_raises(tmp_path) -> None:
    _write(tmp_path, _HEADER + "Foo Ltd,X,,EQ,INE000A01011\n")
    with pytest.raises(ValueError, match="blank"):
        load_universe("nifty50", csv_dir=tmp_path)


def test_duplicate_symbol_with_conflicting_isin_raises(tmp_path) -> None:
    _write(
        tmp_path,
        _HEADER
        + "Foo Ltd,X,FOO,EQ,INE000A01011\n"
        + "Foo Alt,Y,FOO,EQ,INE999Z99999\n",
    )
    with pytest.raises(ValueError, match="FOO"):
        load_universe("nifty50", csv_dir=tmp_path)


def test_identical_duplicate_symbol_is_deduped(tmp_path) -> None:
    _write(
        tmp_path,
        _HEADER
        + "Foo Ltd,X,FOO,EQ,INE000A01011\n"
        + "Foo Ltd,X,FOO,EQ,INE000A01011\n",
    )
    insts = load_universe("nifty50", csv_dir=tmp_path)
    assert [i.symbol for i in insts] == ["FOO"]
