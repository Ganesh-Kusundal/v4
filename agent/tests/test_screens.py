"""A screen's result is sums over its trades: check them by hand. Saved screens round-trip."""

import pytest
from tradex_agent import screens


def _trade(date: str, ret: float, best: float, worst: float, reason: str = "TIME") -> dict:
    return {
        "date": date,
        "symbol": "ABC",
        "ret_pct": ret,
        "best_pct": best,
        "worst_pct": worst,
        "exit_reason": reason,
    }


def test_result_sums_the_trades_by_day_and_by_exit() -> None:
    backtest = {
        "ok": True,
        "period": {"picks": 3},
        "rules": {"fees_included": True},
        "metrics": {"win_rate": 0.67},
        "equity_curve": [{"time": "2025-03-04", "equity": 100500.0}],
        "trades": [
            _trade("2025-03-04", 1.0, 2.0, -0.5),
            _trade("2025-03-04", -2.0, 0.4, -2.5, "SL"),
            _trade("2025-03-05", 3.0, 3.6, -0.3),
        ],
    }
    run = {"ok": True, "as_of_date": "2025-03-05", "rows": [{"symbol": "ABC", "gap_pct": 1.2}]}
    params = {"scan_time": "09:45", "rel_vol_min": 2, "gap_min_pct": None, "lookback_days": 30}

    out = screens.build_screen_test(params, run, backtest, name="gap vol")

    assert out["ok"] and out["view"] == "screen_test" and out["name"] == "gap vol"
    assert out["screen"] == {"scan_time": "09:45", "rel_vol_min": 2}  # unset filters left out
    assert out["by_day"] == [
        {"date": "2025-03-04", "picks": 2, "avg_ret_pct": -0.5},
        {"date": "2025-03-05", "picks": 1, "avg_ret_pct": 3.0},
    ]
    assert out["moves"] == {
        "avg_best_pct": 2.0,
        "avg_worst_pct": -1.1,
        "exits": {"TIME": 2, "SL": 1},
    }
    assert out["today"]["picks"][0]["symbol"] == "ABC"
    assert list(out)[-1] == "trades"  # the long list goes last


def test_a_refused_test_is_passed_on_with_the_screen() -> None:
    refused = {"ok": False, "error": "look_ahead_bias", "detail": "entry must be after scan"}
    out = screens.build_screen_test({"scan_time": "09:45"}, {}, refused)
    assert out["ok"] is False and out["error"] == "look_ahead_bias"
    assert out["screen"] == {"scan_time": "09:45"}


def test_saved_screens_round_trip_and_bad_names_are_refused(tmp_path) -> None:
    path = tmp_path / "screens.json"
    assert screens.load_screens(path) == {}

    screens.save_screen("  Gap  Vol ", {"rel_vol_min": 2, "gap_min_pct": None}, path)
    screens.save_screen("gap vol", {"rel_vol_min": 3}, path)  # same name replaces

    saved = screens.load_screens(path)
    assert list(saved) == ["gap vol"] and saved["gap vol"]["params"] == {"rel_vol_min": 3}
    assert screens.delete_screen("Gap Vol", path) is True
    assert screens.delete_screen("gap vol", path) is False
    assert screens.load_screens(path) == {}
    for bad in ("", "../etc", "a" * 41, "x/y"):
        with pytest.raises(ValueError, match="invalid name"):
            screens.save_screen(bad, {}, path)


def test_the_store_stops_at_its_limit(tmp_path) -> None:
    path = tmp_path / "screens.json"
    for i in range(screens.MAX_SCREENS):
        screens.save_screen(f"s{i}", {}, path)
    with pytest.raises(ValueError, match="delete one first"):
        screens.save_screen("one more", {}, path)
    screens.save_screen("s0", {"rel_vol_min": 2}, path)  # replacing is still allowed


def test_a_screen_keeps_its_relative_volume_upper_limit() -> None:
    from tradex_agent.schemas import ScreenTestArgs

    assert ScreenTestArgs(rel_vol_min=2, rel_vol_max=10).rel_vol_max == 10
    assert "rel_vol_max" in screens.FILTERS
