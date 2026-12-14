"""Capture the recorded-lake goldens for the T41 parity suites.

Run from the repository root:

    .venv/bin/python trading/tests/interface/capture_lake_goldens.py candles
    .venv/bin/python trading/tests/interface/capture_lake_goldens.py intraday
    .venv/bin/python trading/tests/interface/capture_lake_goldens.py momentum
    .venv/bin/python trading/tests/interface/capture_lake_goldens.py --all

It writes ``trading/tests/interface/golden/{candles,intraday,intraday_sl_tp,
momentum}.json``: the exact payloads the lake routes return over the **recorded**
datanlake at ``data/ohlcv``, with the wall clock pinned to the suites' anchor
instant. The three suites import the same helpers used here, so a golden and its
test can never disagree about the payload, the window or the clock.

What changed in T41, and why the shape of this script changed with it:

* It used to import the deleted ``scripts/duckdb_bridge.py`` and seed a temporary
  hive through each suite's ``_seed_lake`` / ``_seed_symbol``. There is no seeding
  here: no bar is written anywhere, and every input file is named in the
  ``_provenance`` block of the golden it backs.
* Dates are absolute. The old capture rewrote the run date into ``<TODAY>``
  placeholders so a fixture anchored on ``date.today()`` could be replayed later;
  with the clock pinned and the data recorded, nothing needs normalizing, so
  ``_norm`` and ``<TODAY>`` are gone.

Goldens this script no longer produces (their suites are outside T41 and were
built on the deleted bridge, not on recorded data): ``breadth``, ``query``,
``gap_sync``, ``correlation``, ``portfolio``, ``simulate``. Their files stay as
they were captured; regenerating them is a separate task.

A capture is only as trustworthy as the lake behind it, so the anchor partitions
are counted from disk and stored in the golden; the suites re-count them on every
run and fail by naming a partition that went away.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT / "trading/tests/interface"))
sys.path.insert(0, str(REPO_ROOT / "trading" / "src"))
GOLDEN_DIR = REPO_ROOT / "trading/tests/interface/golden"

import pandas as pd  # noqa: E402
import test_lake_candles_parity as candles_suite  # noqa: E402
import test_lake_intraday_parity as intraday_suite  # noqa: E402
import test_lake_momentum_parity as momentum_suite  # noqa: E402

LAKE_QUERY_SOURCE = REPO_ROOT / "interfaces/src/tradex_interfaces/routes/lake_query.py"


def _anchor_rows(module) -> dict[str, int]:
    """Bar counts of the partitions the suite names, read now rather than asserted.

    The suites hard-code the same numbers and re-check them on every run, so a
    disagreement here is a capture-time error rather than a red test later.
    """
    out: dict[str, int] = {}
    for rel, expected in module.ANCHOR_ROWS.items():
        path = module.LAKE_ROOT / rel
        frame = pd.read_parquet(path, columns=["timestamp"])
        if len(frame) != expected:
            raise SystemExit(f"{path} holds {len(frame)} bars, the suite expects {expected}")
        out[rel] = len(frame)
    return out


def _provenance(module, command: str, extra: dict | None = None) -> dict:
    return {
        "pinned_as_of": module.PIN_AS_OF.isoformat(),
        "recorded_session": module.RECORDED_SESSION,
        "capture_command": f"python {command}",
        "synthetic_data": False,
        "datalake_root": str(module.DATA_ROOT),
        "anchor_partitions": _anchor_rows(module),
        "lake_query_sha256": hashlib.sha256(LAKE_QUERY_SOURCE.read_bytes()).hexdigest(),
        **(extra or {}),
    }


def _write(name: str, payloads: dict) -> None:
    path = GOLDEN_DIR / f"{name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payloads, indent=2, sort_keys=True) + "\n")
    print(f"wrote {path} ({len(payloads)} cases)")


def capture_candles() -> None:
    module = candles_suite
    out: dict = {
        "_provenance": _provenance(
            module, "trading/tests/interface/capture_lake_goldens.py candles"
        )
    }
    with module.lake_client() as client:
        for interval in ("1m", "5m", "15m"):
            out[f"intraday_{interval}"] = module.post_candles(
                client, {"symbol": "NSE:TCS.NS", "days": 2, "interval": interval}
            )
        out["daily"] = module.post_candles(
            client, {"symbol": module.SYMBOL, "days": 10, "interval": "1d"}
        )
        out["forced_daily"] = module.post_candles(
            client, {"symbol": "BSE:TCS.BO", "days": 5, "interval": "1h"}
        )
        for idx, payload in enumerate(module.UNAVAILABLE_PAYLOADS):
            out[f"unavailable_{idx}"] = module.post_candles(client, payload)
        out["intraday_clamp"] = module.post_candles(
            client, {"symbol": module.SYMBOL, "days": 9999, "interval": "5m"}
        )
        out["daily_clamp"] = module.post_candles(
            client, {"symbol": module.SYMBOL, "days": 99999, "interval": "1d"}
        )
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        empty_root = Path(td) / "data"
        (empty_root / "ohlcv").mkdir(parents=True)
        with module.lake_client(empty_root) as client:
            out["empty"] = module.post_candles(
                client, {"symbol": module.SYMBOL, "days": 5, "interval": "1m"}
            )
    _write("candles", out)


def capture_intraday() -> None:
    module = intraday_suite
    provenance = _provenance(
        module, "trading/tests/interface/capture_lake_goldens.py intraday"
    )
    out = {
        "_provenance": provenance,
        "screener": module.post("/api/lake/intraday-screener", module.SCREENER_PAYLOAD),
        "run": module.post("/api/lake/intraday-screener/run", module.RUN_PAYLOAD),
        "backtest": module.post(
            "/api/lake/intraday-screener/backtest", module.BACKTEST_PAYLOAD
        ),
        "look_ahead": module.post(
            "/api/lake/intraday-screener/backtest", module.LOOK_AHEAD_PAYLOAD
        ),
        "invalid_window": module.post(
            "/api/lake/intraday-screener/backtest", module.INVALID_WINDOW_PAYLOAD
        ),
    }
    import tempfile

    for key, path, payload in (
        ("screener_empty", "/api/lake/intraday-screener", module.SCREENER_PAYLOAD),
        ("run_empty", "/api/lake/intraday-screener/run", module.RUN_PAYLOAD),
        ("backtest_empty", "/api/lake/intraday-screener/backtest", module.BACKTEST_PAYLOAD),
    ):
        with tempfile.TemporaryDirectory() as td:
            empty_root = Path(td) / "data"
            (empty_root / "ohlcv").mkdir(parents=True)
            out[key] = module.post(path, payload, empty_root)
    _write("intraday", out)

    sl_tp = {
        "_provenance": provenance,
        "sl_tp": module.post(
            "/api/lake/intraday-screener/backtest", module.SL_TP_PAYLOAD
        ),
        "sl_tp_mixed": module.post(
            "/api/lake/intraday-screener/backtest", module.SL_TP_MIXED_PAYLOAD
        ),
    }
    _write("intraday_sl_tp", sl_tp)


def capture_momentum() -> None:
    module = momentum_suite
    out = {
        "_provenance": _provenance(
            module,
            "trading/tests/interface/capture_lake_goldens.py momentum",
            {"recorded_ceiling": module.RECORDED_CEILING},
        ),
        "strong": module.momentum(module.STRONG_PAYLOAD, "strong"),
        "weak": module.momentum(module.WEAK_PAYLOAD, "weak"),
        "sma50": module.momentum(module.SMA50_PAYLOAD, "sma50"),
        "clamps": module.momentum(module.CLAMP_PAYLOAD, "clamps"),
    }
    _write("momentum", out)


CAPTURERS = {
    "candles": capture_candles,
    "intraday": capture_intraday,
    "momentum": capture_momentum,
}


def main(argv: list[str]) -> None:
    wanted = list(CAPTURERS) if not argv or argv[0] == "--all" else argv
    unknown = [name for name in wanted if name not in CAPTURERS]
    if unknown:
        raise SystemExit(f"unknown capture target(s): {unknown}; choose from {list(CAPTURERS)}")
    for name in wanted:
        CAPTURERS[name]()


if __name__ == "__main__":
    main(sys.argv[1:])
