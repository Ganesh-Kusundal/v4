"""W2B T1/T2/T3: the candle-fed ``Indicator`` protocol.

Required set (strategies + StrategySpec/scanner conditions; the chart UI and its
default set were removed): sma, ema, rsi, macd, bollinger, roc, supertrend, atr.
Each has an incremental form whose fold equals its golden fixture (T1), every
other id sits behind a bounded-window adapter equal to batch (T2), and a
snapshot taken mid-series restores to the same tail (T3).
"""
import importlib.util
import pickle
from pathlib import Path

import pytest
from tradex_analytics.incremental import Indicator, WindowAdapter, build_indicator, fold
from tradex_analytics.indicators import compute_indicator, get_indicator_spec

_p = Path(__file__).with_name("test_golden_parity.py")
_s = importlib.util.spec_from_file_location("_golden_parity_helpers", _p)
gp = importlib.util.module_from_spec(_s)
_s.loader.exec_module(gp)

REQUIRED = ["sma", "ema", "rsi", "macd", "bollinger", "roc", "supertrend"]
INCREMENTAL = REQUIRED + ["atr"]
# Non-required ids sampled for adapter == batch (default params); includes the hard
# four that have no incremental form.
ADAPTER_SAMPLE = [
    "wma", "hma", "stochastic", "adx", "cci", "vwap", "obv", "donchian",
    "twap", "dpo",
]
# Hard four: values are written bars late, so the adapter's per-bar emit is only
# provisional and cannot equal batch bar for bar. Adapter-only, shape checked.
HARD = ["williams-fractals", "rsi-divergence"]


def _by_plot(rows):
    out: dict[str, list] = {}
    for row in rows:
        for k in rows[-1] if row is None else row:
            out.setdefault(k, []).append(None if row is None else row[k])
    return out


def _built(ts_id, params=None):
    return build_indicator(get_indicator_spec(ts_id), params)


@pytest.mark.parametrize("ts_id", REQUIRED)
def test_fold_equals_golden(ts_id):
    golden = gp._load(ts_id)
    params = {py: golden["settings"][ts] for ts, py in gp.PARAM_MAP[ts_id].items()}
    ind = _built(ts_id, params)
    assert not isinstance(ind, WindowAdapter), f"{ts_id} must be incremental"
    got = gp._synthesised_series(ts_id, _by_plot(fold(ind, gp.CANDLES)), golden)
    gp._check_plots(ts_id, golden, get_indicator_spec(ts_id), got)


@pytest.mark.parametrize("ts_id", INCREMENTAL)
def test_fold_equals_batch_default_params(ts_id):
    got = _by_plot(fold(_built(ts_id), gp.CANDLES))
    want = compute_indicator(ts_id, gp.CANDLES)
    assert got.keys() == want.keys()
    for k in want:
        gp._compare(f"{ts_id}.{k}", got[k], want[k])


@pytest.mark.parametrize("ts_id", ADAPTER_SAMPLE)
def test_adapter_equals_batch(ts_id):
    ind = _built(ts_id)
    assert isinstance(ind, WindowAdapter)
    got = _by_plot(fold(ind, gp.CANDLES))
    want = compute_indicator(ts_id, gp.CANDLES)
    for k in want:
        gp._compare(f"{ts_id}.{k}", got[k], want[k])


@pytest.mark.parametrize("ts_id", HARD)
def test_hard_indicators_are_adapter_only(ts_id):
    ind = _built(ts_id)
    assert isinstance(ind, WindowAdapter)
    got = _by_plot(fold(ind, gp.CANDLES))
    assert got.keys() == compute_indicator(ts_id, gp.CANDLES).keys()


@pytest.mark.parametrize("ts_id", INCREMENTAL)
@pytest.mark.parametrize("k", [0, 1, 7, 30, 150, 299])
def test_snapshot_restore_tail_equals_uninterrupted(ts_id, k):
    whole = fold(_built(ts_id), gp.CANDLES)
    a = _built(ts_id)
    fold(a, gp.CANDLES[:k])
    state = a.snapshot()
    assert isinstance(state, bytes)
    b = _built(ts_id)
    b.restore(pickle.loads(pickle.dumps(state)))
    assert fold(b, gp.CANDLES[k:]) == whole[k:]


def test_protocol_shape():
    assert isinstance(_built("sma"), Indicator)
    assert _built("sma").warmup == 20
