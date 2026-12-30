"""The Market Overview series loader: lake first, Yahoo when the lake has none."""

from __future__ import annotations

from tradex_application.desk.indicators import Bar
from tradex_interfaces.routes import market_overview

_ROW = {"time": "2026-12-11", "open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5, "volume": 0}
_YAHOO = [Bar(time="2026-12-11", open=1, high=1, low=1, close=90.0, volume=0)]


def _lake(monkeypatch, held: set[str]) -> list[str]:
    asked: list[str] = []

    def load(symbol: str, days: int, end: str | None) -> list[dict]:
        asked.append(symbol)
        return [_ROW] if symbol in held else []

    monkeypatch.setattr("tradex_interfaces.lake.daily_bars.load_daily_bars", load)
    return asked


def test_page_symbols_map_to_space_free_lake_partitions(monkeypatch) -> None:
    asked = _lake(monkeypatch, {"NIFTYIT", "BANKNIFTY"})
    monkeypatch.setattr(market_overview, "_yahoo_bars", lambda s, d: [])
    assert market_overview.datalake_loader("NIFTY IT", 30)[1] == "datalake"
    assert market_overview.datalake_loader("^NSEBANK", 30)[1] == "datalake"
    assert asked == ["NIFTYIT", "BANKNIFTY"]


def test_yahoo_is_asked_only_when_the_lake_is_empty(monkeypatch) -> None:
    _lake(monkeypatch, {"NIFTY"})
    calls: list[str] = []

    def yahoo(symbol: str, days: int) -> list[Bar]:
        calls.append(symbol)
        return _YAHOO if symbol == "USDINR=X" else []

    monkeypatch.setattr(market_overview, "_yahoo_bars", yahoo)
    assert market_overview.datalake_loader("NIFTY", 30)[1] == "datalake"
    assert market_overview.datalake_loader("USDINR=X", 30) == (_YAHOO, "yahoo")
    assert market_overview.datalake_loader("^GSPC", 30) == ([], "unavailable")
    assert calls == ["USDINR=X", "^GSPC"]
