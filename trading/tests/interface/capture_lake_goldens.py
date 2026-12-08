"""One-time golden capture for lake parity suites.

Runs each suite's own seeding fixture through the bridge commands and
writes the payloads to ``trading/tests/interface/golden/*.json`` with
today-relative dates normalized to ``<TODAY>`` placeholders. After this
capture the parity suites assert route == golden and never import
``scripts/duckdb_bridge.py`` again, which unblocks deleting the bridge.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT / "trading/tests/interface"))
os.chdir(REPO_ROOT)

import duckdb  # noqa: E402

TODAY = date.today().isoformat()


def _load_bridge():
    spec = importlib.util.spec_from_file_location(
        "duckdb_bridge", REPO_ROOT / "scripts" / "duckdb_bridge.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("duckdb_bridge", module)
    spec.loader.exec_module(module)
    return module


def _norm(value):
    if isinstance(value, dict):
        return {k: _norm(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_norm(v) for v in value]
    if isinstance(value, str):
        return value.replace(TODAY, "<TODAY>")
    return value


def _write(name: str, payloads: dict) -> None:
    path = REPO_ROOT / "trading/tests/interface/golden" / f"{name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(_norm(payloads), indent=2, sort_keys=True) + "\n")
    print(f"wrote {path} ({len(payloads)} cases)")


def _set_env(tmp: Path) -> None:
    os.environ["TRADEX_DATALAKE_ROOT"] = str(tmp / "data")


def capture_breadth(bridge) -> None:
    import test_lake_breadth_parity as suite

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        ohlcv, expected_last = suite._seed_lake(tmp)
        _set_env(tmp)
        bridge.PROJECT_ROOT = tmp
        bridge._gap_metadata = lambda _m: (expected_last, True)
        out = {"breadth": bridge.cmd_market_breadth({"dma": 5, "days": 1})}
        empty_root = tmp / "empty"
        (empty_root / "data" / "ohlcv").mkdir(parents=True)
        os.environ["TRADEX_DATALAKE_ROOT"] = str(empty_root / "data")
        bridge.PROJECT_ROOT = empty_root
        out["empty"] = bridge.cmd_market_breadth({"dma": 20, "days": 3})
        _write("breadth", out)


def capture_momentum(bridge) -> None:
    import test_lake_momentum_parity as suite

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        _ohlcv, _fp, expected_last = suite._seed_lake(tmp)
        _set_env(tmp)
        bridge.PROJECT_ROOT = tmp

        def fake_gap(max_date_str):
            return expected_last, max_date_str is None or max_date_str < expected_last

        bridge._gap_metadata = fake_gap
        out = {}
        out["strong"] = bridge.cmd_screen_momentum(
            {
                "lookback_days": 63,
                "direction": "strong",
                "limit": 15,
                "min_price": 20,
                "only_above_sma50": False,
            }
        )
        out["weak"] = bridge.cmd_screen_momentum(
            {
                "lookback_days": 63,
                "direction": "weak",
                "limit": 5,
                "min_price": 20,
                "only_above_sma50": False,
            }
        )
        out["sma50"] = bridge.cmd_screen_momentum(
            {
                "lookback_days": 63,
                "direction": "strong",
                "limit": 15,
                "min_price": 20,
                "only_above_sma50": True,
            }
        )
        out["clamps"] = bridge.cmd_screen_momentum(
            {
                "lookback_days": 9999,
                "direction": "sideways",
                "limit": 9999,
                "min_price": 20,
                "only_above_sma50": False,
            }
        )
        empty_root = tmp / "empty"
        (empty_root / "data" / "ohlcv").mkdir(parents=True)
        old_year = date.today().year - 2
        old_dir = empty_root / "data" / "ohlcv" / "symbol=OLD" / f"year={old_year}" / "month=01"
        old_dir.mkdir(parents=True)
        con = duckdb.connect()
        try:
            con.execute(
                "CREATE TABLE bars (symbol VARCHAR, timestamp TIMESTAMP, "
                "open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, "
                "volume BIGINT, year INTEGER, month INTEGER)"
            )
            con.execute(
                "INSERT INTO bars VALUES ('OLD', TIMESTAMP '2020-01-02 09:15:00', "
                f"100, 100, 100, 100, 1000, {old_year}, 1)"
            )
            con.execute("COPY bars TO ? (FORMAT PARQUET)", [str(old_dir / "data.parquet")])
        finally:
            con.close()
        os.environ["TRADEX_DATALAKE_ROOT"] = str(empty_root / "data")
        bridge.PROJECT_ROOT = empty_root
        out["empty"] = bridge.cmd_screen_momentum(
            {
                "lookback_days": 63,
                "direction": "strong",
                "limit": 15,
                "min_price": 20,
                "only_above_sma50": False,
            }
        )
        _write("momentum", out)


def capture_candles(bridge) -> None:
    import test_lake_candles_parity as suite

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        ohlcv = tmp / "data" / "ohlcv"
        end = date.today()
        start = end - timedelta(days=suite.SESSIONS - 1)
        suite._seed_symbol(ohlcv, "TCS", start, suite.SESSIONS, base_price=100.0, drift=0.37)
        _set_env(tmp)
        bridge.PROJECT_ROOT = tmp
        out = {}
        for interval in ("1m", "5m", "15m"):
            out[f"intraday_{interval}"] = bridge.cmd_get_candles(
                {"symbol": "NSE:TCS.NS", "days": 2, "interval": interval}
            )
        out["daily"] = bridge.cmd_get_candles({"symbol": "TCS", "days": 10, "interval": "1d"})
        out["forced_daily"] = bridge.cmd_get_candles(
            {"symbol": "BSE:TCS.BO", "days": 5, "interval": "1h"}
        )
        for idx, payload in enumerate(
            [
                {"symbol": "bad symbol!", "days": 5, "interval": "5m"},
                {"symbol": "", "days": 5, "interval": "1d"},
                {"symbol": "NSE:NOPE", "days": 5, "interval": "15m"},
                {"symbol": "IDX:ZZZZ", "days": 5, "interval": "1d"},
            ]
        ):
            out[f"unavailable_{idx}"] = bridge.cmd_get_candles(payload)
        out["intraday_clamp"] = bridge.cmd_get_candles(
            {"symbol": "TCS", "days": 9999, "interval": "5m"}
        )
        out["daily_clamp"] = bridge.cmd_get_candles(
            {"symbol": "TCS", "days": 99999, "interval": "1d"}
        )
        empty_root = tmp / "empty"
        (empty_root / "data" / "ohlcv").mkdir(parents=True)
        os.environ["TRADEX_DATALAKE_ROOT"] = str(empty_root / "data")
        bridge.PROJECT_ROOT = empty_root
        out["empty"] = bridge.cmd_get_candles({"symbol": "TCS", "days": 5, "interval": "1m"})
        _write("candles", out)


def capture_intraday(bridge) -> None:
    import test_lake_intraday_parity as suite

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        _ohlcv, _fp, expected_last = suite._seed_lake(tmp)
        _set_env(tmp)
        bridge.PROJECT_ROOT = tmp

        def fake_gap(max_date_str):
            return expected_last, max_date_str is None or max_date_str < expected_last

        bridge._gap_metadata = fake_gap
        out = {}
        payload = {"limit": 10, "min_price": 20, "min_avg_volume": 50_000}
        out["screener"] = bridge.cmd_intraday_screener(payload)
        run_payload = {"scan_time": "09:45", "max_picks": 5, "min_price": 50}
        out["run"] = bridge.cmd_run_intraday_screener(run_payload)
        backtest_payload = {
            "scan_time": "09:45",
            "entry_time": "09:45",
            "exit_time": "15:15",
            "lookback_days": 10,
            "top_k_per_day": 3,
            "min_price": 50,
            "vol_lookback_days": 5,
        }
        out["backtest"] = bridge.cmd_backtest_intraday_screener(backtest_payload)
        out["look_ahead"] = bridge.cmd_backtest_intraday_screener(
            {"scan_time": "09:50", "entry_time": "09:45", "exit_time": "15:15"}
        )
        out["invalid_window"] = bridge.cmd_backtest_intraday_screener(
            {"scan_time": "09:45", "entry_time": "15:15", "exit_time": "09:50"}
        )
        empty_root = tmp / "empty"
        (empty_root / "data" / "ohlcv").mkdir(parents=True)
        os.environ["TRADEX_DATALAKE_ROOT"] = str(empty_root / "data")
        bridge.PROJECT_ROOT = empty_root
        out["screener_empty"] = bridge.cmd_intraday_screener(payload)
        out["run_empty"] = bridge.cmd_run_intraday_screener(run_payload)
        out["backtest_empty"] = bridge.cmd_backtest_intraday_screener(
            {
                "scan_time": "09:45",
                "entry_time": "09:50",
                "exit_time": "15:15",
                "lookback_days": 10,
                "top_k_per_day": 3,
                "min_price": 50,
            }
        )
        _write("intraday", out)

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        _ohlcv2, _fp2, expected_last = suite._seed_sl_tp_lake(tmp)
        _set_env(tmp)
        bridge.PROJECT_ROOT = tmp

        def fake_gap2(max_date_str):
            return expected_last, max_date_str is None or max_date_str < expected_last

        bridge._gap_metadata = fake_gap2
        base = {
            "scan_time": "09:45",
            "entry_time": "09:50",
            "exit_time": "15:15",
            "lookback_days": 10,
            "top_k_per_day": 3,
            "min_price": 50,
            "vol_lookback_days": 5,
            "rank_by": "pre_ret",
            "slippage_bps": 0,
        }
        out = {
            "sl_tp": bridge.cmd_backtest_intraday_screener(
                {**base, "stop_loss_pct": 2, "target_pct": 3}
            ),
            "sentinel": bridge.cmd_backtest_intraday_screener(base),
        }
        _write("intraday_sl_tp", out)


def capture_query() -> None:
    class _FakeCat:
        def close(self):
            pass

    from types import SimpleNamespace

    from duck_analytics.query import QueryNotAllowedError

    bridge = _load_bridge()
    result = SimpleNamespace(
        columns=["n"],
        rows=[(i,) for i in range(600)],
        row_count=500,
        truncated=True,
        point_in_time_safe=True,
    )
    calls: list[tuple[str, int]] = []

    class _Svc:
        def execute(self, sql, limit=100):
            calls.append((sql, limit))
            return result

    bridge._make_query_service = lambda: (_FakeCat(), _Svc())
    success = bridge.cmd_query_sql({"sql": "SELECT range AS n FROM range(600)", "limit": 9999})

    class _Bad:
        def execute(self, sql, limit=100):
            raise QueryNotAllowedError("DROP TABLE is not allowed")

    bridge._make_query_service = lambda: (_FakeCat(), _Bad())
    refusal = bridge.cmd_query_sql({"sql": "DROP TABLE ohlcv", "limit": 5})
    empty = bridge.cmd_query_sql({"sql": "   ", "limit": 5})
    _write("query", {"success": success, "refusal": refusal, "empty": empty})


def capture_gap_sync(bridge) -> None:
    from types import SimpleNamespace as _NS

    from tradex_domain.instruments import Equity as _Equity
    from tradex_market_data.sync_service import SyncLocked as _Locked

    class _B:
        def connect(self):
            pass

    class _S:
        error = None

        def scan(self, instruments, start, end, *, holidays=None):
            return _NS(gaps=[(_Equity.of("NSE", "AAA"), []), (_Equity.of("NSE", "BBB"), [])])

        def converge(self, instruments, start, end, *, holidays=None):
            if self.error is not None:
                raise self.error
            return _NS(
                requested=10,
                fetched=9,
                written=9,
                converged=True,
                skipped=["CCC"],
                failed={"DDD": "boom"},
                elapsed_s=12.345,
            )

    class _Storage:
        def __init__(self, base_path):
            self.base_path = Path(base_path)

    class _Cfg:
        def __init__(self, **kw):
            self.kwargs = kw
            self.budget_seconds = kw.get("budget_seconds")

    def _discover(symbols_filter):
        names = ["AAA", "BBB", "CCC"]
        if symbols_filter:
            wanted = {s.strip().upper() for s in symbols_filter if s.strip()}
            names = [n for n in names if n in wanted]
        return [_Equity.of("NSE", n) for n in names]

    svc = _S()
    bridge._load_env_local = lambda: None
    bridge._discover_existing_instruments = _discover
    bridge.ParquetStorage = _Storage
    bridge.SyncConfig = _Cfg
    bridge.SyncService = lambda b, s, c: svc
    import tradex_brokers as _brokers_pkg

    _orig_paper = _brokers_pkg.PaperBroker
    _brokers_pkg.PaperBroker = _B

    out = {}
    out["dry_run"] = bridge.cmd_gap_sync({"dry_run": True})
    out["no_symbols"] = bridge.cmd_gap_sync({"symbols": ["ZZZ"], "dry_run": True})

    def _no_broker(candidate):
        raise RuntimeError(f"no creds for {candidate}")

    import tradex_runtime.live as _live

    _orig_build = _live.build_broker_from_env
    _live.build_broker_from_env = _no_broker
    try:
        out["broker_unavailable"] = bridge.cmd_gap_sync({})
    finally:
        _live.build_broker_from_env = _orig_build

    _live.build_broker_from_env = lambda candidate: (
        _B()
        if candidate == "dhan"
        else (_ for _ in ()).throw(RuntimeError(f"no creds for {candidate}"))
    )
    import tradex_market_data.symbol_resolve as _sr

    _orig_resolve = _sr.resolve_universe_symbols

    def _resolve(b, instruments):
        kept = [i for i in instruments if i.symbol != "CCC"]
        return _NS(ok=kept, quarantine=["CCC"], renamed=[("OLD", "BBB")])

    _sr.resolve_universe_symbols = _resolve
    try:
        out["converge"] = bridge.cmd_gap_sync({})
        svc2 = _S()
        svc2.error = _Locked("another sync holds the lock")
        bridge.SyncService = lambda b, s, c: svc2
        out["sync_locked"] = bridge.cmd_gap_sync({})
    finally:
        _live.build_broker_from_env = _orig_build
        _sr.resolve_universe_symbols = _orig_resolve
        _brokers_pkg.PaperBroker = _orig_paper
    for key in ("dry_run", "no_symbols"):
        # Window dates are today-relative; normalize to placeholder.
        for wk in ("window_start", "window_end"):
            if wk in out[key]:
                out[key][wk] = "<DATE>"
    _write("gap_sync", out)


def main() -> None:
    bridge = _load_bridge()
    capture_breadth(bridge)
    capture_momentum(bridge)
    capture_candles(bridge)
    capture_intraday(bridge)
    capture_query()
    capture_gap_sync(bridge)


if __name__ == "__main__":
    main()
