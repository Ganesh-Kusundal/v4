"""The model reviewer: a reply reaches a run only as a diff that validates against the menu.

A stub ``ChatModel`` returns fixed text; nothing here calls a provider.
"""

from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta
from decimal import Decimal

import pytest
from tradex_agent.brain_reviewer import Rejected, model_proposer, parse_reply, replay_proposer
from tradex_agent.llm import ChatMessage
from tradex_domain import OHLC, Candle, Timeframe
from tradex_domain.instruments import Equity
from tradex_domain.rule_set import MENU, RuleSet
from tradex_domain.value_objects import Price, Quantity
from tradex_execution.brain_ledger import BrainLedger
from tradex_replay.backtest import BacktestResult
from tradex_replay.brain import BrainConfig, Proposal, ProposalContext, holdout, run_brain

INST = Equity.of("NSE", "AAA")
CONFIG = BrainConfig(
    symbols=("AAA",), start=date(2024, 1, 1), end=date(2024, 2, 19),
    train_days=10, slice_days=10, holdout_days=10, min_round_trips=3,
)
SEED = RuleSet(strategy_id="sma_cross", params={"fast": 5, "slow": 20})
DIAGNOSTICS = {
    "rows": [{"dimension": "time", "bucket": "open", "n": 12, "wins": 3, "net_pnl": -410.5,
              "avg_win": 90.0, "avg_loss": -80.0, "fees": 31.0, "worst_mae": 120.0}],
    "scorecard": {"net_pnl": -410.5, "max_drawdown_pct": -3.2, "win_rate": 0.25,
                  "expectancy": -34.2, "profit_factor": 0.6, "round_trips": 12, "fees": 31.0},
    "skipped_by_reason": {"entry window": 4},
}
TRIED = [
    {"cycle": None, "rule_hash": "h0", "diff": None, "status": "seed", "reason": "",
     "net_pnl": None},
    {"cycle": 0, "rule_hash": "h1", "diff": {"params.fast": 3}, "status": "rejected",
     "reason": "net P&L 1 is not above the version in force's 2", "net_pnl": 1.0},
]
MENU_SMA = {k: v for k, v in MENU.items() if k not in ("strategy_id", "risk_fraction")}


def _context(tried=TRIED, menu=MENU_SMA, rule_set=SEED) -> ProposalContext:
    return ProposalContext(rule_set, DIAGNOSTICS, tuple(tried), menu, 2)


class Stub:
    """A ``ChatModel`` replying with *replies* in turn (an Exception is raised)."""

    def __init__(self, *replies):
        self.replies, self.seen, self.tools = list(replies), [], []

    def complete(self, messages, tools):
        self.seen.append(messages)
        self.tools.append(tools)
        reply = self.replies[min(len(self.seen), len(self.replies)) - 1]
        if isinstance(reply, Exception):
            raise reply
        return ChatMessage(role="assistant", content=reply)


def _reply(*diffs) -> str:
    return json.dumps(
        {"proposals": [{"diagnosis": "d", "hypothesis": "h", "diff": d} for d in diffs]})


def test_prompt_contains_diagnostics_menu_and_tried_ideas_and_no_holdout_dates():
    stub = Stub(_reply({"params.fast": 8}))
    model_proposer(stub)(_context())
    assert stub.tools == [[]] and len(stub.seen) == 1
    prompt = "\n".join(m.content for m in stub.seen[0])
    for expected in (
        '"sma_cross"', '"fast": 5',                      # the rule set in force
        "net_pnl", "-410.5", "open", "entry window",     # scorecard, table, skipped by reason
        "params.fast", "regime_filter", "supertrend",    # the menu, with its choices
        "09:15", "0.5", "5.0",                           # window and numeric bounds
        '{"params.fast": 3}', "rejected",                # the ideas already tried
        '"proposals"', "at most 2",                      # the reply shape
    ):
        assert expected in prompt, expected
    assert "risk_fraction" not in prompt and "capital" not in prompt  # not in this menu
    assert str(holdout(CONFIG)[0]) not in prompt


def test_a_valid_reply_becomes_proposals_with_prompt_and_reply_attached():
    text = _reply({"params.fast": 8}, {"side": "long"})
    stub = Stub(text)
    out = model_proposer(stub)(_context())
    assert [p.diff.changes for p in out] == [{"params.fast": 8}, {"side": "long"}]
    assert all(isinstance(p, Proposal) and p.invalid == "" for p in out)
    assert all(p.reply == text and p.prompt == "\n".join(m.content for m in stub.seen[0])
               for p in out)
    assert (out[0].diagnosis, out[0].hypothesis) == ("d", "h")


_P = {"diagnosis": "x", "hypothesis": "y", "diff": {"side": "long"}}


@pytest.mark.parametrize("reply,reason", [
    ("I think you should use VWAP.", "not JSON"),
    ('{"proposals": [{"diagnosis": "x", "hypothesis": "y", "diff": {"capital": 1}}]}', "capital"),
    ('{"proposals": [{"diagnosis": "x", "hypothesis": "y", "diff": {"risk_fraction": "0.9"}}]}',
     "risk_fraction"),
    ('{"proposals": [{"diff": {"side": "long"}}]}', "hypothesis"),
    (json.dumps({"proposals": [_P, _P, _P]}), "at most 2"),
    ('{"proposals": [], "note": "nothing"}', ""),
    ('Sure! {"proposals": []} Hope that helps.', ""),  # the one leniency: first { to last }
    ('{"proposals": [{"diagnosis": "x", "hypothesis": "y", "diff": {"params.fast": 4}}]}',
     "params.fast"),
    ('{"proposals": [{"diagnosis": "x", "hypothesis": "y", "diff": {"side": "long", '
     '"vwap_side": "with", "regime_filter": "supertrend"}}]}', "3 fields"),
    ('{"props": []}', "proposals"),
    (json.dumps({"proposals": [{"diagnosis": "x", "hypothesis": "y",
                                "diff": {"entry_window": ["09:30\n", "14:00"]}}]}), "entry_window"),
    ("[1, 2]", "not JSON"),
])
def test_parse_reply(reply, reason):
    out = parse_reply(reply, _context())
    if reason == "":
        assert out == []
    else:
        assert len(out) == 1 and isinstance(out[0], Rejected), out
        assert reason in out[0].reason and out[0].raw


def test_one_good_and_one_bad_proposal_in_the_same_reply():
    bad = {"diagnosis": "x", "hypothesis": "y", "diff": {"capital": 1}}
    out = parse_reply(json.dumps({"proposals": [_P, bad]}), _context())
    assert isinstance(out[0], Proposal) and isinstance(out[1], Rejected)


# --- the loop, with the model in it -------------------------------------------------------

def _bars() -> list[Candle]:
    out, day = [], date(2023, 12, 15)
    while day <= CONFIG.end:
        for i in range(8):
            px = Price(value=Decimal(100))
            out.append(Candle(
                instrument=INST, timeframe=Timeframe.M5,
                ohlc=OHLC(open=px, high=px, low=px, close=px),
                volume=Quantity(value=Decimal(1000)),
                timestamp=datetime.combine(day, time(9, 15)) + timedelta(minutes=5 * i),
            ))
        day += timedelta(days=1)
    return out


BARS = _bars()


def _lake(symbols, timeframe, start, end):
    return [b for b in BARS if start <= b.timestamp <= end]


def _engine(rule_set, bars, warmup=()):
    """Flat equity, no fills: every candidate is run (a trial) and none is adopted."""
    return BacktestResult(
        total_return=0.0, sharpe=rule_set.params["fast"] / 10, max_drawdown=0.0, num_trades=0,
        fills=[], equity_curve=[1_000_000.0] * (len(bars) + 1),
    )


def _run(ledger, proposer):
    return run_brain(ledger, CONFIG, SEED, load_bars=_lake, run_fn=_engine,
                     stress_run_fn=_engine, proposer=proposer)


@pytest.fixture
def ledger(tmp_path):
    led = BrainLedger(tmp_path / "a.sqlite")
    yield led
    led.close()


def test_a_diff_already_in_tried_is_rejected_as_repeated(ledger):
    stub = Stub(_reply({"params.fast": 8}), _reply({"params.fast": 8}),
                _reply({"params.fast": 8}))
    run = _run(ledger, model_proposer(stub))
    assert [(p["status"], p["reply"] != "") for p in ledger.proposals(run)] == [
        ("rejected", True), ("repeated", True), ("repeated", True)]
    assert len(ledger.trial_sharpes(run)) == 1


def test_model_error_is_one_rejected_entry_and_the_cycle_continues(ledger):
    stub = Stub(RuntimeError("provider down"), _reply({"params.fast": 8}),
                _reply({"params.slow": 30}))
    run = _run(ledger, model_proposer(stub))
    rows = ledger.proposals(run)
    assert [p["status"] for p in rows] == ["invalid", "rejected", "rejected"]
    assert "model error" in rows[0]["reason"] and "provider down" in rows[0]["reason"]
    assert rows[0]["prompt"] and rows[0]["reply"] == ""
    assert len(ledger.cycles(run)) == 3 and len(stub.seen) == 3


def test_invalid_replies_are_logged_but_are_not_trials(ledger):
    prose = "Use VWAP."
    stub = Stub(prose, _reply({"capital": 1}), _reply({"params.fast": 8}))
    run = _run(ledger, model_proposer(stub))
    rows = ledger.proposals(run)
    assert [p["status"] for p in rows] == ["invalid", "invalid", "rejected"]
    assert rows[0]["reply"] == prose and "not JSON" in rows[0]["reason"] and rows[0]["prompt"]
    assert "capital" in rows[1]["reason"]
    assert len(ledger.trial_sharpes(run)) == 1  # only the one that validated


def test_a_deeply_nested_reply_is_rejected_stored_and_the_run_continues(ledger):
    nested = '{"a": ' + "[" * 20_000 + "]" * 20_000 + "}"  # under the cap, over the parser's depth
    stub = Stub(nested, _reply({"params.fast": 8}), _reply({"params.slow": 30}))
    run = _run(ledger, model_proposer(stub))
    rows = ledger.proposals(run)
    assert [p["status"] for p in rows] == ["invalid", "rejected", "rejected"]
    assert rows[0]["reply"] == nested and rows[0]["prompt"] and "not JSON" in rows[0]["reason"]


def test_an_oversized_reply_is_rejected_and_stored_truncated(ledger):
    huge = "x" * 200_000
    run = _run(ledger, model_proposer(Stub(huge, _reply({"params.fast": 8}), "{}")))
    row = ledger.proposals(run)[0]
    assert row["status"] == "invalid" and row["reason"] == "reply too long"
    assert row["reply"] == huge[:50_000]
    assert len(ledger.cycles(run)) == 3


def test_the_diff_is_canonical_not_the_models_spelling():
    out = parse_reply(_reply({"loss_cooldown_bars": " 10\n", "gap_max_pct": "1.50"}), _context())
    assert out[0].diff.changes == {"loss_cooldown_bars": 10, "gap_max_pct": 1.5}


_WALL_CLOCK = {"created_at", "finished_at", "wall_seconds"}


def _dump(ledger, run):
    return {
        "run": {k: v for k, v in ledger.get_run(run).items() if k not in _WALL_CLOCK},
        "cycles": ledger.cycles(run),
        "proposals": ledger.proposals(run),
        "versions": [v.to_dict() for v in ledger.versions(run)],
        "trials": ledger.trial_sharpes(run),
    }


@pytest.mark.parametrize("replies", [
    # a valid pair, prose, a model error
    [_reply({"params.fast": 8}, {"params.slow": 30}), "Use VWAP.", RuntimeError("down")],
    # an empty list (logged as one entry), a valid one, the same idea again
    ['{"proposals": []}', _reply({"params.fast": 8}), _reply({"params.fast": 8})],
])
def test_replay_proposer_reproduces_the_original_ledger(tmp_path, replies):
    original, copy = BrainLedger(tmp_path / "o.sqlite"), BrainLedger(tmp_path / "c.sqlite")
    run = _run(original, model_proposer(Stub(*replies)))
    replayed = _run(copy, replay_proposer(original, run))  # no model is passed in
    assert replayed == run
    assert _dump(copy, replayed) == _dump(original, run)
    assert any(p["prompt"] for p in original.proposals(run))
    original.close()
    copy.close()


def test_selector_menu_allows_selector_fields_rejects_bogus_and_shows_selector_in_prompt():
    from tradex_agent.brain_reviewer import _prompt
    from tradex_domain.rule_set import SELECTOR_MENU
    from tradex_domain.selector import SelectorSpec

    sel_rule_set = RuleSet(
        strategy_id="sma_cross",
        params={"fast": 5, "slow": 20},
        selector=SelectorSpec(scan_time="09:45", top_k=5),
    )
    ctx = _context(menu={**MENU_SMA, **SELECTOR_MENU}, rule_set=sel_rule_set)

    # _prompt() must include "selector" in the rule set shown to the model
    messages = _prompt(ctx)
    prompt_text = "\n".join(m.content for m in messages)
    assert '"selector"' in prompt_text
    assert '"scan_time": "09:45"' in prompt_text

    # parse_reply() must accept valid selector.* proposals
    ok = parse_reply(_reply({"selector.top_k": 3}), ctx)
    assert len(ok) == 1
    assert isinstance(ok[0], Proposal)
    assert ok[0].diff.changes == {"selector.top_k": 3}

    # parse_reply() must reject unknown selector.* keys
    bad = parse_reply(_reply({"selector.bogus": 3}), ctx)
    assert len(bad) == 1
    assert isinstance(bad[0], Rejected)
    assert "selector.bogus" in bad[0].reason


def test_prompt_system_adapts_to_intraday_selector_and_swing_contexts():
    from tradex_agent.brain_reviewer import _prompt
    from tradex_domain.rule_set import SELECTOR_MENU
    from tradex_domain.selector import SelectorSpec

    # 1. Intraday (default)
    intraday_sys = _prompt(_context())[0].content
    assert "intraday equity strategy" in intraday_sys
    assert "swing" not in intraday_sys.lower()

    # 2. Dynamic selector
    sel_rs = RuleSet(
        strategy_id="sma_cross",
        params={"fast": 5, "slow": 20},
        selector=SelectorSpec(),
    )
    sel_sys = _prompt(_context(menu={**MENU_SMA, **SELECTOR_MENU}, rule_set=sel_rs))[0].content
    assert "selector" in sel_sys.lower()
    assert "selector.*" in sel_sys

    # 3. Swing (ema_cross_long or no entry_window in menu)
    swing_rs = RuleSet(
        strategy_id="ema_cross_long",
        params={"fast": 10, "slow": 50, "stop_atr": 2.0},
    )
    swing_menu = {k: v for k, v in MENU.items() if k not in ("strategy_id", "entry_window")}
    swing_sys = _prompt(_context(menu=swing_menu, rule_set=swing_rs))[0].content
    assert "swing" in swing_sys.lower()
    assert "intraday equity strategy" not in swing_sys.lower()

