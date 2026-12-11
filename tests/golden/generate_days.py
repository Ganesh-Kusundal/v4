#!/usr/bin/env python3
"""Generate the six W0 golden days (T1) into ``tests/golden/days/*.json``.

Base bars come from the production seeder
``trading/scripts/seed_e2e_datalake.py`` (run here as a subprocess into a
scratch lake; the seeder itself is not modified — it is W1B-owned). Each
scenario day is a deterministic transform of one seeded date's bars:
per-bar shifts preserve OHLC validity (open/high/low/close move together),
truncation/removal only drop bars. Re-running reproduces the same files.

Usage: ``.venv/bin/python tests/golden/generate_days.py``
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DAYS_DIR = Path(__file__).resolve().parent / "days"
SEED_SCRIPT = REPO_ROOT / "trading" / "scripts" / "seed_e2e_datalake.py"
SYMBOL = "RELIANCE"
SEED = 20260913
END = "2026-07-03"  # Friday; six session days back to 2026-06-25 (trend)
NBARS = 375  # 09:15..15:29


def _round2(value: float) -> float:
    return float(Decimal(str(value)).quantize(Decimal("0.01")))


def _shift(bar: dict, delta: float) -> dict:
    out = dict(bar)
    for key in ("open", "high", "low", "close"):
        out[key] = _round2(bar[key] + delta)
    return out


def _seed_bars_by_day(lake_root: Path) -> dict[str, list[dict]]:
    for sub in ("domain/src", "brokers/src", "trading/src"):
        sys.path.insert(0, str(REPO_ROOT / sub))
    from tradex_market_data.parquet_storage import ParquetStorage

    frame = ParquetStorage(str(lake_root)).read(symbols=[SYMBOL])
    assert not frame.empty, "seeded lake is empty"
    by_day: dict[str, list[dict]] = defaultdict(list)
    for row in frame.sort_values("timestamp").itertuples(index=False):
        ts = row.timestamp
        ts = ts.to_pydatetime() if hasattr(ts, "to_pydatetime") else ts
        by_day[ts.strftime("%Y-%m-%d")].append(
            {
                "timestamp": ts.strftime("%Y-%m-%dT%H:%M:%S"),
                "open": _round2(float(row.open)),
                "high": _round2(float(row.high)),
                "low": _round2(float(row.low)),
                "close": _round2(float(row.close)),
                "volume": int(row.volume),
            }
        )
    for day, bars in by_day.items():
        assert len(bars) == NBARS, f"{day}: seeded {len(bars)} bars, expected {NBARS}"
    assert len(by_day) == 6, f"expected 6 seeded days, got {sorted(by_day)}"
    return dict(sorted(by_day.items()))


def _buy_sell_orders(
    bars: list[dict], *, buy_at: int = 10, bracket: dict | None = None
) -> list[dict]:
    orders = [
        {
            "bar_index": buy_at,
            "side": "BUY",
            "quantity": 10,
            "reason": "golden-entry",
        }
    ]
    if bracket:
        orders[0].update(bracket)
    orders.append(
        {
            "bar_index": len(bars) - 10,
            "side": "SELL",
            "quantity": 10,
            "reason": "golden-exit",
        }
    )
    return orders


def _day(name: str, scenario: str, date: str, bars: list[dict], orders: list[dict],
         extra: dict | None = None, transform: str = "") -> dict:
    doc = {
        "name": name,
        "scenario": scenario,
        "symbol": SYMBOL,
        "exchange": "NSE",
        "date": date,
        "source": {
            "generator": "tests/golden/generate_days.py",
            "seed_script": "trading/scripts/seed_e2e_datalake.py",
            "seed": SEED,
            "end": END,
            "base_date": date,
            "transform": transform,
        },
        "orders": orders,
        "candles": bars,
    }
    if extra:
        doc.update(extra)
    return doc


def build_days(by_day: dict[str, list[dict]]) -> dict[str, dict]:
    dates = sorted(by_day)
    days: dict[str, dict] = {}

    # 1. trend — seeded walk with an upward drift of 0.06/bar (~+22.5/day).
    src = by_day[dates[0]]
    bars = [_shift(b, 0.06 * i) for i, b in enumerate(src)]
    days["trend"] = _day(
        "trend", "steady uptrend session", dates[0], bars, _buy_sell_orders(bars),
        transform="per-bar shift +0.06*i",
    )

    # 2. gap-through-stop — flat for 90 bars, then a -300 gap (~-23%).
    src = by_day[dates[1]]
    bars = [dict(b) if i < 90 else _shift(b, -300.0) for i, b in enumerate(src)]
    entry = bars[10]["close"]
    bracket = {
        "stop_loss_price": _round2(entry * 0.97),
        "target_price": _round2(entry * 1.05),
    }
    days["gap-through-stop"] = _day(
        "gap-through-stop", "gap down through the declared stop", dates[1], bars,
        _buy_sell_orders(bars, bracket=bracket),
        transform="bars 0..89 unchanged; bars 90.. shifted -300.00",
    )

    # 3. circuit — ramp to +20% over the first close by bar 30, then locked flat.
    src = by_day[dates[2]]
    limit_close = _round2(src[0]["close"] * 1.20)
    bars = []
    for i, b in enumerate(src):
        if i < 30:
            target = src[0]["close"] + (limit_close - src[0]["close"]) * i / 30
            bars.append(_shift(b, target - b["close"]))
        else:
            locked = _shift(b, limit_close - b["close"])
            locked["volume"] = 0
            bars.append(locked)
    days["circuit"] = _day(
        "circuit", "limit-up lock at +20% from bar 30", dates[2], bars,
        _buy_sell_orders(bars, buy_at=5),
        transform="ramp to first_close*1.20 by bar 30, flat after; volume 0 after lock",
    )

    # 4. half-day — session truncated at 13:00 (225 bars: 09:15..12:59).
    src = by_day[dates[3]][:225]
    days["half-day"] = _day(
        "half-day", "early close; bars stop after 12:59", dates[3], src,
        _buy_sell_orders(src),
        transform="first 225 bars only",
    )

    # 5. feed-drop — minutes 120..149 (11:15..11:44) missing mid-session.
    src = by_day[dates[4]]
    bars = [b for i, b in enumerate(src) if not 120 <= i < 150]
    days["feed-drop"] = _day(
        "feed-drop", "30-minute mid-session feed gap", dates[4], bars,
        _buy_sell_orders(bars),
        transform="bars 120..149 removed",
    )

    # 6. restart-mid-day — full session; the harness restarts the engine
    # after bar 187 (fresh engine + fresh run-scoped store for segment 2).
    src = by_day[dates[5]]
    days["restart-mid-day"] = _day(
        "restart-mid-day", "process restart mid-session", dates[5], src,
        _buy_sell_orders(src),
        extra={"restart_after_bar_index": 187},
        transform="unchanged seeded bars",
    )

    return days


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="w0-golden-lake-") as tmp:
        lake = Path(tmp) / "lake"
        proc = subprocess.run(
            [
                sys.executable, str(SEED_SCRIPT),
                "--root", str(lake), "--days", "6", "--seed", str(SEED),
                "--end", END, "--force",
            ],
            cwd=str(REPO_ROOT), capture_output=True, text=True, check=False,
        )
        if proc.returncode != 0:
            print(proc.stdout, file=sys.stderr)
            print(proc.stderr, file=sys.stderr)
            return proc.returncode
        by_day = _seed_bars_by_day(lake)

    DAYS_DIR.mkdir(parents=True, exist_ok=True)
    for name, doc in build_days(by_day).items():
        path = DAYS_DIR / f"{name}.json"
        path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        print(f"{path}: {len(doc['candles'])} candles, {len(doc['orders'])} orders")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
