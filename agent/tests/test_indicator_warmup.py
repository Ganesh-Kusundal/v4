"""An indicator over a window is computed on earlier history, then cut to the window."""

from tradex_agent import tools

DAY = 86_400


def test_a_window_warms_up_on_earlier_bars_and_returns_only_the_window(monkeypatch):
    start = tools._ist_epoch("2026-12-01")
    sent = {}

    def fake_api(method, path, body=None):
        sent.update(body)
        times = range(start - 30 * DAY, start + 5 * DAY, DAY)
        return {"id": "sma", "points": [{"time": t, "value": 1.0} for t in times]}

    monkeypatch.setattr(tools, "_api", fake_api)
    out = tools.compute_indicator(symbol="reliance", indicator="sma", start="2026-12-01", tail=3)

    assert sent["from"] == tools._ist_epoch("2025-07-19")  # 500 days before the window
    assert [p["time"] for p in out["points"]][0] == "2026-12-01T00:00:00"
    assert out["count"] == len(out["points"]) == 5  # the whole window, not `tail`


def test_an_intraday_window_reaches_back_ten_days_and_no_window_keeps_tail(monkeypatch):
    sent = {}

    def fake_api(method, path, body=None):
        sent.update(body)
        return {"id": "rsi", "points": [{"time": i, "value": 1.0} for i in range(50)]}

    monkeypatch.setattr(tools, "_api", fake_api)
    tools.compute_indicator(symbol="X", indicator="rsi", interval="1m", start="2026-12-31")
    assert sent["from"] == tools._ist_epoch("2026-12-21")
    assert len(tools.compute_indicator(symbol="X", indicator="rsi", tail=7)["points"]) == 7
