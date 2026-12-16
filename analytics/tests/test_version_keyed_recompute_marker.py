"""W2B T8 marker: the version-keyed recompute path stays reachable until W3A.

``strategy/core/engine.py`` and ``replay/backtest.py`` still drive
``AnalyticsRuntime`` / ``CachedAnalyticsView``. W3A removes this test when it
executes master T4 (delete ``cache.py`` version path / ``views.py`` recompute).
"""
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).parents[3] / "analytics" / "tests"))
from test_views import _candle  # noqa: E402
from tradex_analytics.runtime import AnalyticsRuntime  # noqa: E402
from tradex_domain import Equity, Timeframe  # noqa: E402


def test_batch_indicator_recomputes_on_new_version():
    rt = AnalyticsRuntime()
    inst = Equity.of("NSE", "TCS").instrument_id
    for i in range(10):
        rt.ingest(_candle("TCS", i))
    view = rt.view(inst, Timeframe.M1)
    n = len(view.indicator("wma", period=3)["value"])  # non-incremental: cache path
    rt.ingest(_candle("TCS", 10))
    assert len(rt.view(inst, Timeframe.M1).indicator("wma", period=3)["value"]) == n + 1
