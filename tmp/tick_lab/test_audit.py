"""The audit must catch a corrupted simulation; each case breaks one thing."""
import copy
from datetime import date

import pytest

import audit
import sim

DAY, SYM = date(2026, 12, 24), "MMTC"
_real = sim.simulate
_cache = {}


def _sim(*a, **k):      # the audit runs the same day several times; simulate each variant once
    key = (k.get("path"), None if k.get("m1") is None else len(k["m1"]))
    if key not in _cache:
        _cache[key] = _real(*a, **k)
    return copy.deepcopy(_cache[key])


def _exit(r):
    return next(f for f in r["fills"] if f["reason"] != "entry")


def bad_price(r, k):
    _exit(r)["px"] += 1.0


def bad_size(r, k):
    r["fills"][0]["qty"] -= 1


def bad_pnl(r, k):
    _exit(r)["dpnl"] += 500.0


def bad_tick(r, k):
    r["ticks"][100] = (r["ticks"][100][0], r["ticks"][100][1] + 5)


def ignored_stop(r, k):      # pretend the stop sat somewhere the price had already crossed
    first = r["fills"][0]
    r["stops"] = [(t, v + (5 if first["side"] == "buy" else -5) if v is not None else v) for t, v in r["stops"]]


def future_leak(r, k):       # a fill that exists only when the whole day is known
    if k.get("m1") is None and k.get("path") is None:
        r["fills"][0]["px"] += 0.05


@pytest.mark.parametrize("tamper,word", [
    (None, None), (bad_price, "fill"), (bad_size, "size"), (bad_pnl, "money"),
    (bad_tick, "ticks"), (ignored_stop, "stop"), (future_leak, "lookahead")])
def test_audit_catches(monkeypatch, tamper, word):
    def fake(*a, **k):
        r = _sim(*a, **k)
        if tamper:
            tamper(r, k)
        return r
    monkeypatch.setattr(sim, "simulate", fake)
    fails = audit.audit_case(SYM, DAY)["fails"]
    if tamper is None:
        assert fails == []
    else:
        assert any(x.startswith(word) for x in fails), fails
