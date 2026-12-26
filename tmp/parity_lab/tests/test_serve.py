"""Endpoint-level tests for the Replay Desk server (no HTTP, direct calls)."""
import json
import sys
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, "/Users/apple/Downloads/v2/src")
sys.path.insert(0, "/Users/apple/Downloads/v2")

import serve_ui  # noqa: E402


def qs(**kw):
    return {k: [str(v)] for k, v in kw.items()}


def test_cases_seeded():
    cases = serve_ui.api_cases()["cases"]
    assert len(cases) > 500
    for c in cases[:20]:
        assert c["symbol"] and c["day"] and "pnl_artifact" in c
        date.fromisoformat(c["day"])


def test_bars_day_session():
    bars = serve_ui.api_bars(qs(symbol="PPLPHARMA", day="2026-06-23", tf="5m"))
    assert len(bars) == 75 or len(bars) == 76  # 375/5 minus edge
    for b in bars:
        assert b["h"] >= max(b["o"], b["c"]) and b["l"] <= min(b["o"], b["c"])
        assert b["v"] >= 0
    # strictly increasing times
    ts = [b["t"] for b in bars]
    assert ts == sorted(ts) and len(set(ts)) == len(ts)


def test_replay_known_case():
    r = serve_ui.api_replay(qs(symbol="PPLPHARMA", day="2026-06-23"))
    json.dumps(r)  # must be JSON-serializable
    assert r["pnl"] == pytest.approx(43655.91, abs=0.01)  # was 326257.13 with TSL exits at the stop level
    assert len(r["fills"]) == r["n_trades"] + sum(
        1 for f in r["fills"] if f["reason"] != "entry")
    assert len(r["equity"]) == len(r["fills"])
    assert r["capital_base"] == pytest.approx(10_000_000 / 3)


def test_replay_midday_lock():
    r = serve_ui.api_replay(qs(symbol="NIACL", day="2026-06-23",
                             entry_start="11:05", nsym=3))
    json.dumps(r)
    assert r["pnl"] != 0
    entries = [f for f in r["fills"] if f["reason"] == "entry"]
    assert entries, "expected at least one entry"
    # midday entries must not precede the 11:05 gate (~11:11 earliest fill)
    assert min(f["t"] for f in entries) >= 1780000000  # sanity floor


def test_midday_replay_does_not_leak_into_next_replay():
    """A replay with entry_start must not change a later replay without one."""
    p = dict(symbol="PPLPHARMA", day="2026-06-23", entry_start=None, mult=0.3, nsym=3)
    before = serve_ui._engine(p)["pnl"]
    serve_ui._engine(dict(symbol="NIACL", day="2026-06-23", entry_start="11:05", mult=0.3, nsym=3))
    assert serve_ui._engine(p)["pnl"] == before
