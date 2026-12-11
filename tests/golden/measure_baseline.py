"""Reproducer for baseline_timings.json (W0 T5, added by INT at wave-0 review).

Seeds a scratch lake with the same parameters the W0 implementer used,
loads RELIANCE 1m bars through ParquetMarketProvider, and times
``BacktestEngine().run`` (internal engine, as routes/chart.py constructs
it) with ``SmaCrossStrategy(fast=3, slow=6)`` over 3 reps. Writes
``baseline_timings.json`` next to this file. The figure is a single-symbol
baseline only — the brief's Nifty-500 window was NOT run, and targets must
not be read off this number (see the JSON note).
"""

from __future__ import annotations

import json
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

SEED_SCRIPT = REPO_ROOT / "trading" / "scripts" / "seed_e2e_datalake.py"
OUT = Path(__file__).resolve().parent / "baseline_timings.json"
START = datetime(2026, 6, 29, 9, 15, tzinfo=UTC)
END = datetime(2026, 7, 3, 15, 29, tzinfo=UTC)


def main() -> None:
    from tradex_domain import Equity, Timeframe
    from tradex_market_data.market_provider import ParquetMarketProvider
    from tradex_market_data.parquet_storage import ParquetStorage
    from tradex_replay.backtest import BacktestEngine
    from tradex_strategy.extensions.strategies.sma_cross import SmaCrossStrategy

    with tempfile.TemporaryDirectory(prefix="w0-baseline-") as scratch:
        subprocess.run(
            [
                sys.executable,
                str(SEED_SCRIPT),
                "--root",
                scratch,
                "--days",
                "5",
                "--seed",
                "20260913",
                "--end",
                "2026-07-03",
                "--force",
            ],
            cwd=str(REPO_ROOT),
            check=True,
            capture_output=True,
            text=True,
        )
        provider = ParquetMarketProvider(store=ParquetStorage(scratch))
        instrument = Equity.of("NSE", "RELIANCE")
        series = provider.history(instrument, Timeframe.M1, START, END)
        candles = list(series.candles)
        runs: list[float] = []
        result = None
        for _ in range(3):
            strategy = SmaCrossStrategy(
                strategy_id="w0-baseline-sma", instrument=instrument, fast=3, slow=6
            )
            started = time.perf_counter()
            result = BacktestEngine().run(strategy, list(candles))
            runs.append(time.perf_counter() - started)

    doc = {
        "recorded_at": datetime.now(UTC).isoformat(),
        "note": (
            "Baseline timing on today's code (W0 T5): recorded, not targeted. "
            "Smallest honest run exercising the backtest path: one seeded "
            "symbol, five 1m sessions. The brief's Nifty 500 window was NOT "
            "run; targets for later waves must not be read off this "
            "single-symbol figure. Reproduce with tests/golden/measure_baseline.py."
        ),
        "reproducer": "python tests/golden/measure_baseline.py",
        "what_was_run": {
            "path": (
                "ParquetMarketProvider/MarketWindowLoader -> BacktestEngine().run "
                "(internal ExecutionEngine, as routes/chart.py constructs it)"
            ),
            "strategy": "SmaCrossStrategy(strategy_id='w0-baseline-sma', fast=3, slow=6)",
            "universe_size": 1,
            "symbols": ["RELIANCE"],
            "timeframe": "1m",
            "window": {
                "start": "2026-06-29 09:15:00",
                "end": "2026-07-03 15:29:00",
                "bar_count": len(candles),
            },
            "seed_command": (
                "python trading/scripts/seed_e2e_datalake.py --root <scratch> "
                "--days 5 --seed 20260913 --end 2026-07-03 --force"
            ),
            "result_of_timed_run": {
                "num_trades": result.num_trades if result is not None else None,
                "fills": result.num_trades if result is not None else None,
            },
        },
        "reps": len(runs),
        "runs_seconds": [round(r, 6) for r in runs],
        "median_seconds": round(statistics.median(runs), 6),
    }
    OUT.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    print(f"bars={len(candles)} runs={doc['runs_seconds']} median={doc['median_seconds']}")


if __name__ == "__main__":
    main()
