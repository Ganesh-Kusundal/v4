#!/usr/bin/env python3
"""Backfill fundamentals reference data into the FundamentalsStore.

    python trading/scripts/sync_fundamentals.py --symbols NSE:RELIANCE,NSE:TCS
    python trading/scripts/sync_fundamentals.py --universe nifty50 --dry-run

Without ``--store-dir`` the destination is ``FundamentalsStore``'s own default
root, printed at the end of the run.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

# Add project roots to path (same bootstrap as trading/scripts/sync_universe.py)
project_root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(project_root / "market_data" / "src"))
sys.path.insert(0, str(project_root / "brokers" / "src"))
sys.path.insert(0, str(project_root / "domain" / "src"))

from tradex_domain.universe import available_universes  # noqa: E402
from tradex_domain.value_objects import InstrumentId  # noqa: E402
from tradex_market_data.fundamentals.providers import build_providers  # noqa: E402
from tradex_market_data.fundamentals.store import FundamentalsStore  # noqa: E402
from tradex_market_data.fundamentals.sync import SyncFundamentalsService  # noqa: E402

log = logging.getLogger("tradex.scripts.fundamentals")


def _ids(args: argparse.Namespace) -> list[InstrumentId]:
    if args.symbols:
        return [InstrumentId.parse(s.strip()) for s in args.symbols.split(",") if s.strip()]
    from tradex_domain.universe import load_universe  # noqa: PLC0415 — optional path

    # load_universe returns Equity instruments, not symbol strings.
    return [i.instrument_id for i in load_universe(args.universe)]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--symbols", default="", help="Comma-separated InstrumentIds, e.g. NSE:RELIANCE,NSE:TCS"
    )
    parser.add_argument(
        "--universe",
        default="nifty50",
        help=(
            f"Universe CSV when --symbols is empty (available: {', '.join(available_universes())})"
        ),
    )
    parser.add_argument(
        "--store-dir",
        default=None,
        help=(
            "FundamentalsStore base dir (default: the store's own root, "
            "<datalake_root>/fundamentals)"
        ),
    )
    parser.add_argument("--no-nse", action="store_true", help="Skip the NSE provider")
    parser.add_argument("--no-yahoo", action="store_true", help="Skip the Yahoo provider")
    parser.add_argument(
        "--dry-run", action="store_true", help="Print the plan; fetch and write nothing"
    )
    args = parser.parse_args()

    ids = _ids(args)
    providers = build_providers(
        nse_enabled=not args.no_nse, yahoo_enabled=not args.no_yahoo
    )
    if args.dry_run:
        print(f"would sync {len(ids)} instruments via {[p.name for p in providers]}")
        return 0
    # ``None`` lets the store pick its own default root, so the backfill lands
    # exactly where the online read path looks; ``root`` is that directory.
    store = FundamentalsStore(args.store_dir)
    wrote = SyncFundamentalsService(store, providers).sync(ids)
    print(f"synced {wrote}/{len(ids)} instruments -> {store.root}")
    # Zero writes means every provider was down (or produced nothing): exit 1 so a
    # cron entry can detect the outage instead of logging a green run.
    return 0 if wrote else 1


if __name__ == "__main__":
    sys.exit(main())
