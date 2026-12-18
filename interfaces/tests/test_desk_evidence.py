from datetime import date, datetime, timedelta
from decimal import Decimal

from tradex_application.desk.candidate import CandidateQuote, assemble_candidate
from tradex_application.desk.indicators import Bar
from tradex_domain.risk_budget import RiskLimits
from tradex_interfaces.desk_evidence import EvidenceSources, gather_inputs

BIG = Decimal(10**12)
LIMITS = RiskLimits(
    max_order_value=BIG, max_position_value=BIG, max_orders_per_minute=100,
    max_daily_loss_amt=BIG, max_drawdown_pct=Decimal(100),
)
SAT_NOON = datetime(2026, 12, 19, 12, 0)
FRI_1000 = datetime(2026, 12, 18, 10, 0)


def _daily() -> list[Bar]:
    start = date(2026, 12, 18) - timedelta(days=59)
    return [
        Bar(f"{start + timedelta(days=i)}T00:00:00", 100 + i, 101 + i, 99 + i, 100.5 + i, 1000.0)
        for i in range(60)
    ]


def _intraday() -> list[Bar]:
    out = []
    for day in ("2026-12-17", "2026-12-18"):
        for i in range(26):
            m = 9 * 60 + 15 + 15 * i
            out.append(Bar(f"{day}T{m // 60:02d}:{m % 60:02d}:00", 500, 501, 499, 500.5, 1000.0))
    return out


def fake_sources(**overrides) -> EvidenceSources:
    base = dict(
        daily_bars=lambda s, d: _daily(),
        intraday_bars=lambda s, d: _intraday(),
        quote=lambda s: {"ltp": 500.0, "prev_close": 490.0, "ts": 1766032200000,
                         "ohlc": {"open": 495.0}},
        depth=lambda s: {"bids": [[500.0, 1200.0]], "asks": [[500.05, 900.0]]},
        news=lambda s: [{"heading": "h", "published_time": 1, "summary": None,
                         "article_link": "u"}],
        restrictions=lambda s: __import__(
            "tradex_application.desk.candidate", fromlist=["x"]
        ).RestrictionsInput(series="EQ", is_t2t="no", free_float_pct=50.0),
        sector=lambda s: "Oil Gas & Consumable Fuels",
    )
    base.update(overrides)
    return EvidenceSources(**base)


def test_inputs_are_built_from_every_source():
    inputs, failed = gather_inputs("RELIANCE", fake_sources(), now_ist=FRI_1000)
    assert failed == ()
    assert inputs.sector == "Oil Gas & Consumable Fuels"
    assert {b.time[:10] for b in inputs.session_bars} == {"2026-12-18"}
    assert {b.time[:10] for b in inputs.prior_session_bars} == {"2026-12-17"}
    assert inputs.now_minutes_ist == 600
    assert (inputs.bid_price, inputs.ask_price, inputs.bid_depth_qty) == (500.0, 500.05, 1200.0)
    assert inputs.quote == CandidateQuote(ltp=500.0, prev_close=490.0, ts=1766032200000, open=495.0)
    assert inputs.news[0].summary == ""


def test_a_failed_source_is_reported_not_raised():
    def boom(_):
        raise RuntimeError("vendor down")

    inputs, failed = gather_inputs(
        "RELIANCE", fake_sources(news=boom, restrictions=lambda s: None), now_ist=FRI_1000
    )
    assert failed == ("news", "restrictions")
    assert inputs.news == () and inputs.restrictions is None


def test_weekend_uses_the_last_session_as_complete():
    inputs, _ = gather_inputs("RELIANCE", fake_sources(), now_ist=SAT_NOON)
    assert {b.time[:10] for b in inputs.session_bars} == {"2026-12-18"}
    assert inputs.now_minutes_ist == 930


def test_no_session_bars_assembles_and_fails_gate_5_closed():
    inputs, failed = gather_inputs(
        "RELIANCE", fake_sources(intraday_bars=lambda s, d: []), now_ist=FRI_1000
    )
    assert "intraday_bars" in failed
    assembled = assemble_candidate(inputs, LIMITS)
    assert assembled.metrics is None
    assert assembled.candidate.orb_breakout_with_volume is False


def test_unknown_symbol_gets_a_non_empty_sector():
    inputs, _ = gather_inputs("NOTREAL", fake_sources(sector=lambda s: None), now_ist=FRI_1000)
    assert inputs.sector == "Unknown"


def test_depth_with_an_empty_side_fails_the_source():
    _, failed = gather_inputs(
        "RELIANCE", fake_sources(depth=lambda s: {"bids": [], "asks": [[1, 1]]}), now_ist=FRI_1000
    )
    assert failed == ("depth",)


def test_a_payload_missing_a_key_fails_that_source_not_the_gather():
    inputs, failed = gather_inputs(
        "RELIANCE",
        fake_sources(quote=lambda s: {"ltp": 1.0}, news=lambda s: [{"summary": "no heading"}]),
        now_ist=FRI_1000,
    )
    assert failed == ("quote", "news")
    assert inputs.quote is None and inputs.news == ()


def test_naive_candle_timestamps_are_read_as_utc():
    from types import SimpleNamespace as NS

    from tradex_interfaces.desk_evidence import build_sources

    def val(x):
        return NS(value=x)

    candle = NS(
        timestamp=datetime(2026, 12, 18, 4, 0),  # naive 04:00 UTC = 09:30 IST
        ohlc=NS(open=val(1), high=val(2), low=val(1), close=val(2)),
        volume=val(5),
    )
    state = NS(history=NS(history=lambda *a: NS(candles=[candle])))
    bars = build_sources(state, None).intraday_bars("RELIANCE", date(2026, 12, 18))
    assert [b.time for b in bars] == ["2026-12-18T09:30:00"]
