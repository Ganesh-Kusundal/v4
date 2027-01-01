"""TradeX v4 CLI — argparse-based command-line interface.

Commands: quote, order, health, scanner, positions, account, orders, watch,
serve, sync.
Uses only stdlib (argparse, json); ``serve`` lazily imports the optional
FastAPI/uvicorn stack.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from decimal import Decimal
from typing import Any


def _build_parser() -> argparse.ArgumentParser:
    """Build and return the CLI argument parser.

    Returns
    -------
    argparse.ArgumentParser
        The configured parser.
    """
    parser = argparse.ArgumentParser(
        prog="tradex-v4", description="TradeX v4 Trading Platform"
    )
    parser.add_argument(
        "--env-file",
        default=None,
        help="optional KEY=VALUE file to load with override (explicit opt-in)",
    )
    sub = parser.add_subparsers(dest="command")

    # quote command
    q = sub.add_parser("quote", help="Get quote for an instrument")
    q.add_argument("exchange", help="Exchange (NSE, BSE, NFO, etc.)")
    q.add_argument("symbol", help="Symbol (e.g., RELIANCE)")

    # order command
    o = sub.add_parser("order", help="Place an order")
    o.add_argument("exchange")
    o.add_argument("symbol")
    o.add_argument("side", choices=["BUY", "SELL"])
    o.add_argument("quantity", type=int)
    o.add_argument("--type", default="MARKET", choices=["MARKET", "LIMIT"])
    o.add_argument("--price", type=float, default=None)

    # health command
    sub.add_parser("health", help="Check system health")

    # scanner command
    sub.add_parser("scanner", help="Run scanner")

    # positions command
    pos_parser = sub.add_parser("positions", help="List all positions")
    pos_parser.set_defaults(func=cmd_positions)

    # account command
    acc_parser = sub.add_parser("account", help="Show account info")
    acc_parser.set_defaults(func=cmd_account)

    # orders command
    ord_parser = sub.add_parser("orders", help="List orders")
    ord_parser.set_defaults(func=cmd_orders)

    # watch command
    watch_parser = sub.add_parser("watch", help="Watch live quotes for an instrument")
    watch_parser.add_argument("instrument", help="Instrument ID (e.g., NSE:RELIANCE)")
    watch_parser.add_argument("--count", type=int, default=10, help="Number of quotes to show")
    watch_parser.set_defaults(func=cmd_watch)

    # serve command — TradeX HTTP API (FastAPI + uvicorn)
    serve_parser = sub.add_parser("serve", help="Start the TradeX HTTP API (FastAPI + uvicorn)")
    serve_parser.add_argument("--host", default="127.0.0.1", help="Bind host (default 127.0.0.1)")
    serve_parser.add_argument("--port", type=int, default=8080, help="Bind port (default 8080)")
    serve_parser.add_argument(
        "--broker",
        default="PAPER",
        type=str.upper,
        choices=["PAPER", "DHAN", "UPSTOX"],
        help="Shorthand: PAPER = --orders paper --data none; DHAN/UPSTOX = "
        "--orders live --data <that broker> (default PAPER)",
    )
    serve_parser.add_argument(
        "--data",
        type=str.lower,
        choices=["none", "auto", "dhan", "upstox"],
        help="Where market data comes from. auto = every broker that signs in, "
        "with per-call failover between them. With --orders paper this gives "
        "live prices with simulated orders (data brokers cannot place orders)",
    )
    serve_parser.add_argument(
        "--orders",
        type=str.lower,
        choices=["paper", "live"],
        help="Where orders go: paper (simulated) or live (the --data broker)",
    )
    serve_parser.add_argument(
        "--workers",
        type=int,
        default=1,
        help="uvicorn worker processes (default 1; >1 refused unless "
        "--allow-split-brain-workers: each worker boots its own session "
        "with an independent book)",
    )
    serve_parser.add_argument(
        "--reload",
        action="store_true",
        help="uvicorn auto-reload on source changes (dev; refused unless "
        "--allow-split-brain-workers: the reloaded process boots its own "
        "session with an independent book)",
    )
    serve_parser.add_argument(
        "--allow-split-brain-workers",
        action="store_true",
        help="allow --workers>1/--reload despite split-brain: every worker "
        "process boots its own session with independent books and rate "
        "limits while sharing the runtime files and datalake",
    )
    serve_parser.set_defaults(func=cmd_serve)

    # sync command — historical OHLCV data sync
    sync_parser = sub.add_parser("sync", help="Sync historical OHLCV data")
    sync_parser.add_argument(
        "--start", default=None,
        help="Start date YYYY-MM-DD (default: auto-detect from latest stored data)")
    sync_parser.add_argument("--end", default=None,
                             help="End date YYYY-MM-DD (default: today)")
    sync_parser.add_argument(
        "--universe", default="nifty500",
        choices=["nifty50", "nifty100", "nifty200", "nifty500"],
        help="Universe to sync (default: nifty500)")
    sync_parser.add_argument("--timeframe", default="1m", choices=["1m"],
                             help="Bar resolution (1-minute only)")
    sync_parser.add_argument(
        "--broker", default="dhan", choices=["dhan", "upstox", "auto"],
        help="History source (default: dhan). upstox is ~4x faster for gaps up to "
             "30 days but capped at 2000 calls per 30 minutes; dhan serves 90 days "
             "a call and suits deep history. auto picks upstox for a window of 30 "
             "days or less (dhan if upstox cannot connect), else dhan")
    sync_parser.add_argument("--workers", type=int, default=None,
                             help="Concurrent fetch threads (default: 6 for dhan, "
                                  "4 for upstox)")
    sync_parser.add_argument("--batch-size", type=int, default=20,
                             help="Symbols per batch (default: 20)")
    sync_parser.add_argument("--skip-existing", action="store_true", default=True,
                             help="Skip symbols with full coverage (default: on)")
    sync_parser.add_argument("--no-skip-existing", action="store_false", dest="skip_existing",
                             help="Re-fetch all symbols regardless of existing data")
    sync_parser.add_argument("--min-gap-stamps", type=int, default=1,
                             help="Leave holes shorter than N stamps unfetched (default: 1)")
    sync_parser.add_argument("--tail-days", type=int, default=None,
                             help="Scan only each symbol's last N stored days "
                                  "(default: the whole window)")
    sync_parser.add_argument("--no-open-stamps", action="store_true",
                             help="Do not fetch a missing 09:15 bar")
    sync_parser.add_argument("--only-symbols", default="",
                             help="Comma-separated symbols to sync, nothing else")
    sync_parser.add_argument("--skip-symbols", default="",
                             help="Comma-separated symbols to leave out. A symbol "
                                  "that returns empty is usually resolving to the "
                                  "wrong security; check that first")
    sync_parser.add_argument("--budget", type=float, default=480.0,
                             help="Seconds to work before exiting resumable (default: 480)")
    sync_parser.add_argument("--backoff-base", type=float, default=1.0,
                             help="Initial backoff after a throttled batch, seconds (default: 1)")
    sync_parser.add_argument("--dry-run", action="store_true",
                             help="Use PaperBroker with synthetic data")
    sync_parser.set_defaults(func=cmd_sync)

    lake_parser = sub.add_parser(
        "lake", help="Datalake ops: stats/audit/clean/rename/rescale/reconcile/backfill/sync-*"
    )
    lake_parser.add_argument("rest", nargs=argparse.REMAINDER)

    return parser


def run_cli(argv: list[str] | None = None, runtime: Any | None = None) -> int:
    """Run the CLI with optional runtime context.

    Parameters
    ----------
    argv : list[str] | None
        Command-line arguments. If None, uses sys.argv.
    runtime : Any | None
        Optional runtime context (session, config, etc.).

    Returns
    -------
    int
        Exit code.
    """
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:  # argparse errors exit(2)
        code = exc.code if isinstance(exc.code, int) else 2
        return code

    if args.command is None:
        parser.print_help(sys.stderr)
        return 2

    if args.command == "health":
        if runtime is None:
            print("ok")
            return 0
        state = runtime.session.state.value
        print(f"session={state} environment={runtime.config.environment}")
        return 0

    if args.command == "serve":
        # Reuses a bound runtime session in paper mode (avoids a second
        # boot); live brokers always boot their own from the environment.
        return args.func(args, runtime)

    if args.command == "sync":
        # Sync is self-contained — no runtime session needed.
        return args.func(args)

    if runtime is None:
        print("no runtime bound")
        return 1

    if args.command == "quote":
        from tradex_config.env import from_env
        from tradex_domain import Equity
        from tradex_runtime.startup import boot

        # via from_env, not a hand-built AppConfig: AC-10 makes a missing risk
        # limit a refusal to boot, and from_env is the only route that can
        # carry a complete policy (all five limits, from TRADEX_RISK_*).
        session = boot(from_env())
        try:
            eq = Equity.of(args.exchange, args.symbol)
            quote = session.broker.ltp(eq)
            print(json.dumps({"symbol": args.symbol, "ltp": str(quote.value)}, indent=2))
        except KeyError:
            print(f"no quote for {args.symbol}")
            return 0
        except Exception as exc:  # noqa: BLE001 — loud CLI failure
            print(f"quote failed: {exc}")
            return 1
        finally:
            session.stop()
        return 0

    if args.command == "order":
        from tradex_config.env import from_env
        from tradex_domain import (
            Equity,
            OrderRequest,
            OrderSide,
            OrderType,
            Price,
            Quantity,
        )
        from tradex_runtime.startup import boot

        # via from_env: same reason as the quote command above.
        session = boot(from_env())
        try:
            eq = Equity.of(args.exchange, args.symbol)
            req = OrderRequest(
                instrument=eq,
                side=OrderSide(args.side),
                order_type=OrderType(args.type),
                quantity=Quantity(Decimal(str(args.quantity))),
                price=Price(Decimal(str(args.price))) if args.price else None,
            )
            engine = session.engine
            assert engine is not None  # full boot always constructs the engine
            receipt = engine.submit(req)
            print(
                json.dumps(
                    {"order_id": receipt.order_id.value, "status": receipt.status},
                    indent=2,
                )
            )
        except Exception as exc:  # noqa: BLE001 — loud CLI failure
            print(f"order failed: {exc}")
            return 1
        finally:
            session.stop()
        return 0

    if args.command == "scanner":
        print(json.dumps({"results": []}, indent=2))
        return 0

    if args.command in ("positions", "account", "orders"):
        # M8: these read the runtime main() bound, exactly as cmd_serve
        # receives it — never a second, empty paper session.
        if hasattr(args, "func"):
            return args.func(args, runtime)
    if args.command == "watch" and hasattr(args, "func"):
        return args.func(args)

    parser.print_help(sys.stderr)
    return 2


def _should_preboot_runtime(args: Any) -> bool:
    """Whether ``main()`` should pre-boot a default runtime session.

    ``serve`` boots its own session when ``--data`` is supplied or when the
    resolved order broker is not paper; skipping pre-boot avoids booting and
    immediately tearing down a second session on the same paper journal.
    """
    if args.command != "serve":
        return True
    from tradex_domain import BrokerId

    try:
        broker_name, data_name = _serve_split(args)
    except ValueError:
        return False
    if data_name is not None:
        return False
    return BrokerId(broker_name) is BrokerId.PAPER


def main(argv: list[str] | None = None) -> int:
    """TradeX v4 CLI entry point (console script ``tradex``).

    Parses arguments first (the old implementation read ``args.env_file``
    before ``args`` existed and crashed with ``UnboundLocalError`` on every
    invocation), loads an optional env file, boots the paper session, then
    delegates command dispatch to :func:`run_cli` — the single source of
    truth for command behaviour. Passing a runtime keeps the quote/order
    commands functional (without one, ``run_cli`` prints "no runtime bound").

    Returns
    -------
    int
        Exit code (0 on success).
    """
    import types

    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:  # argparse errors exit(2); --help exits 0
        return exc.code if isinstance(exc.code, int) else 2

    # Load optional env file before boot (explicit opt-in, v3 pattern).
    if args.env_file:
        from pathlib import Path

        from tradex_config.env import load_env_file

        env_path = Path(args.env_file)
        if env_path.exists():
            names = load_env_file(env_path, override=True)
            # AC-17 / lane 5d: record which credential file was loaded so boot
            # can assert it is not readable beyond its owner. Set BEFORE boot
            # runs, and only when the file actually exists.
            os.environ["TRADEX_ENV_FILE"] = str(env_path)
            print(f"env_file={env_path} ({len(names)} entries)")

    if args.command == "lake":
        # Lake ops are self-contained (cli_lake builds its own stores);
        # delegate the raw remainder without booting a session.
        from tradex_interfaces.cli_lake import main as lake_main

        return lake_main(list(getattr(args, "rest", []) or []))

    if args.command == "sync":
        # Sync is self-contained (see run_cli) — it builds its own brokers,
        # fetcher, and store. Booting a session here only to discard it made
        # `tradex sync` unusable: the AC-10 risk gate refuses to boot without a
        # complete policy, so the command died before reaching its own dispatch.
        return run_cli(argv)

    if not _should_preboot_runtime(args):
        return run_cli(argv, runtime=None)

    from tradex_config.env import RemovedSettingError, from_env
    from tradex_runtime.startup import boot

    # via from_env: the operator's TRADEX_RISK_* policy has to reach boot, and
    # a literal AppConfig here cannot carry one (AC-10 refuses to boot without
    # a complete risk policy, which made every `tradex` command unusable).
    #
    # The reconciliation monitor is built by boot() itself (T19b: the seam
    # builder lives in tradex_runtime now), which matters here because this
    # is the session ``tradex serve`` reuses in paper mode: cmd_serve skips
    # its own boot for a bound runtime, so a monitor built only there would
    # never exist for a paper server.
    try:
        session = boot(from_env())
    except RemovedSettingError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    runtime = types.SimpleNamespace(
        session=session,
        config=types.SimpleNamespace(environment=session.mode.upper()),
    )
    try:
        return run_cli(argv, runtime=runtime)
    finally:
        session.stop()


def _session_of(runtime: Any) -> tuple[Any, bool]:
    """The session the quote commands read: the bound runtime's, else a fresh
    paper one. Returns ``(session, owns_session)`` — a session this call
    booted is the only one the caller may ``stop()`` (M8: ``main`` boots one
    runtime for every command, and the quote commands must read it rather
    than boot a second, empty paper book).
    """
    session = getattr(runtime, "session", None)
    if session is not None:
        return session, False
    from tradex_runtime.session import TradingSession

    fresh = TradingSession.paper()
    fresh.start()
    return fresh, True


def cmd_positions(args: Any, runtime: Any = None) -> int:
    """List all positions with unrealized P&L.

    Reads the bound runtime's session when one is passed (``main`` always
    binds one); only a missing runtime boots a fresh paper session, and only
    that session is stopped on the way out.
    """
    session, owns_session = _session_of(runtime)
    try:
        engine = session.engine
        assert engine is not None  # paper() always constructs the engine
        positions = engine.cache.all_positions()

        if not positions:
            print("No positions")
            return 0

        print(
            f"{'Symbol':<20} {'Qty':>10} {'Avg Price':>12} {'LTP':>12} "
            f"{'Unrealized P&L':>16}"
        )
        print("-" * 74)

        for pos in positions:
            iid = pos.instrument.instrument_id
            symbol = f"{iid.exchange}:{iid.underlying}"
            qty = str(pos.quantity.value)
            avg_price = str(pos.avg_price.value)
            # LTP would come from market service in real usage
            ltp = "N/A"
            # Unrealized P&L (Position.unrealized_pnl), never market_value:
            # market_value is quantity × avg price — cost basis, not P&L (M8).
            pnl_money = getattr(pos, "unrealized_pnl", None)
            pnl = (
                str(getattr(pnl_money, "amount", pnl_money))
                if pnl_money is not None
                else "N/A"
            )
            print(f"{symbol:<20} {qty:>10} {avg_price:>12} {ltp:>12} {pnl:>16}")

        return 0
    finally:
        if owns_session:
            session.stop()


def cmd_account(args: Any, runtime: Any = None) -> int:
    """Show account balance and margin."""
    session, owns_session = _session_of(runtime)
    try:
        account = session.broker.get_account()

        print(f"Account: {account.account_id}")
        print(f"Balance: {account.balance}")

        return 0
    finally:
        if owns_session:
            session.stop()


def cmd_orders(args: Any, runtime: Any = None) -> int:
    """List open orders."""
    session, owns_session = _session_of(runtime)
    try:
        engine = session.engine
        assert engine is not None  # paper() always constructs the engine
        orders = engine.all_orders()

        if not orders:
            print("No orders")
            return 0

        print(f"{'Order ID':<20} {'Symbol':<20} {'Side':<8} {'Status':<12} {'Qty':>10}")
        print("-" * 75)

        for order in orders:
            order_id = str(order.order_id)
            oid = order.instrument.instrument_id
            symbol = f"{oid.exchange}:{oid.underlying}"
            side = order.side.value
            status = order.status.value
            qty = str(order.quantity.value)
            print(f"{order_id:<20} {symbol:<20} {side:<8} {status:<12} {qty:>10}")

        return 0
    finally:
        if owns_session:
            session.stop()


def cmd_serve(args: Any, runtime: Any = None) -> int:
    """Start the TradeX HTTP API (FastAPI + uvicorn) against a booted session.

    Paper mode reuses the bound runtime session when present (``main`` always
    provides one), so ``tradex serve`` never boots a second paper broker.
    Live brokers always boot their own session from the environment; the
    explicit CLI invocation is the confirmation gate.
    """
    # `kill -USR1 <pid>` writes every thread's stack to the server log: the
    # only way to see what a stalled server is doing without stopping it.
    import faulthandler  # noqa: PLC0415
    import signal  # noqa: PLC0415

    if hasattr(signal, "SIGUSR1"):
        try:
            faulthandler.register(signal.SIGUSR1, all_threads=True)
        except (OSError, ValueError):  # stderr is not a real file (captured)
            pass
    # F15 split-brain guard: --workers>1/--reload spawn child processes that
    # each boot their OWN session (independent paper books, rate limits and
    # feed state) while sharing the runtime files and datalake, so orders
    # land in different books per worker. Refuse for ALL modes by default,
    # before any session boots; --allow-split-brain-workers is the explicit
    # opt-in. The programmatic live refusal in start_fastapi_server remains.
    if (getattr(args, "workers", 1) > 1 or getattr(args, "reload", False)) and not getattr(
        args, "allow_split_brain_workers", False
    ):
        print(
            "serve failed: --workers>1/--reload refused: each worker process "
            "boots its own session with independent books and rate limits "
            "while sharing runtime files and the datalake (split-brain). "
            "Pass --allow-split-brain-workers to accept that explicitly, "
            "or run separate `tradex serve` instances on different ports."
        )
        return 1

    from tradex_domain import BrokerId
    from tradex_runtime.startup import boot

    from tradex_interfaces.fastapi_app import (
        _require_loopback_bind,
        start_fastapi_server,
    )

    try:
        broker_name, data_name = _serve_split(args)
    except ValueError as exc:
        print(f"serve failed: {exc}")
        return 1
    broker_id = BrokerId(broker_name)
    mode = "paper" if broker_id is BrokerId.PAPER else "live"
    reused = broker_id is BrokerId.PAPER and runtime is not None and data_name is None
    session: Any = None
    data_brokers: dict[str, Any] = {}
    try:
        _require_loopback_bind(broker_id, mode, args.host)
        if reused:
            session = getattr(runtime, "session", None)
            if session is None:
                reused = False
        if session is None:
            # Both constructions go through from_env: AC-10 refuses to boot a
            # session with an incomplete risk policy, and neither the
            # TradingSession.paper()/live() factories nor a literal AppConfig
            # can carry one. from_env is the only route that reads the
            # operator's TRADEX_RISK_* policy. The explicit --broker argument
            # is honoured over the env default.
            from tradex_config.env import from_env, serve_config

            config = serve_config(from_env(), broker_id=broker_id, mode=mode)
            # boot() builds and starts the reconciliation daemon itself
            # (T19b) and hands it to the session, which owns its lifecycle.
            if data_name is not None:
                # ``main`` already booted a plain paper session on the same
                # paper journal; two books on one journal is split-brain.
                bound = getattr(runtime, "session", None)
                if bound is not None:
                    bound.stop()
                # Read-only by construction: order operations stay disabled.
                from tradex_domain import SDKError
                from tradex_runtime.live import build_broker_from_env

                names = ("dhan", "upstox") if data_name == "auto" else (data_name,)
                for name in names:
                    try:
                        data_brokers[name] = build_broker_from_env(
                            name, allow_order_operations=False
                        )
                    # Use whoever signs in.
                    except (SDKError, OSError, ValueError, KeyError, RuntimeError) as exc:
                        print(f"data broker {name} unavailable: {type(exc).__name__}")
                if not data_brokers:
                    raise RuntimeError("no data broker could be built from the environment")
            session = boot(
                config,
                wire_strategies=mode == "live" and bool(config.execution.strategy_ids),
                data_brokers=data_brokers or None,
            )
        assert session is not None
        start_fastapi_server(
            session,
            host=args.host,
            port=args.port,
            workers=args.workers,
            reload=args.reload,
        )
    except KeyboardInterrupt:
        return 0
    except Exception as exc:  # noqa: BLE001 — loud CLI failure
        print(f"serve failed: {exc}")
        return 1
    finally:
        if session is not None and not reused:
            session.stop()
    return 0


def _serve_split(args: Any) -> tuple[str, str | None]:
    """Resolve serve's flags to (order broker, data broker or None).

    ``--broker`` alone keeps its old meaning. ``--data``/``--orders`` name the
    two halves; paper orders with a data broker is the one new combination.
    """
    data = getattr(args, "data", None)
    orders = getattr(args, "orders", None)
    if data is None and orders is None:
        return args.broker, None
    if args.broker != "PAPER":
        raise ValueError("use --broker alone, or --data/--orders without it")
    data = data or "none"
    orders = orders or "paper"
    if orders == "live":
        if data in ("none", "auto"):
            raise ValueError("--orders live needs --data dhan or --data upstox")
        return data.upper(), None
    if data == "none":
        return "PAPER", None
    if getattr(args, "workers", 1) > 1 or getattr(args, "reload", False):
        raise ValueError("--data with paper orders runs in one process: drop --workers/--reload")
    return "PAPER", data


def cmd_sync(args: Any) -> int:
    """Sync historical OHLCV data for a date range.

    Self-contained: builds its own broker and store — no runtime session
    needed. This is the one sync path: scan, fetch only the holes, re-scan.
    One run per lake at a time.
    """
    from pathlib import Path

    from tradex_market_data.paths import datalake_root
    from tradex_market_data.sync_service import SyncLocked, sync_lock

    try:
        with sync_lock(Path(datalake_root())):
            return _run_sync(args)
    except SyncLocked as e:
        print(f"error: {e}")
        return 1


def _run_sync(args: Any) -> int:
    import logging
    from datetime import datetime, timedelta
    from pathlib import Path

    from tradex_domain.market_calendar import (
        IST,
        NSE_HOLIDAY_YEARS,
        to_ist_naive,
    )

    # Naive IST wall clock, whatever zone the host runs in.
    try:
        end = (datetime.strptime(args.end, "%Y-%m-%d") if args.end
               else to_ist_naive(datetime.now(IST)))
    except ValueError as e:
        print(f"error: invalid end date: {e}")
        return 1

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s  %(levelname)-7s  %(name)s  %(message)s",
    )

    # Lazy imports to avoid circular deps
    from tradex_config.env import load_env_file
    from tradex_domain.universe import load_universe
    from tradex_market_data.parquet_storage import ParquetStorage
    from tradex_market_data.paths import datalake_root
    from tradex_runtime.live import build_broker_from_env

    # Repo root for .env.local and data/
    # Extracted: interfaces/src/tradex_interfaces/cli.py → parents[3] == repo
    ROOT = Path(__file__).resolve().parents[3]
    env_path = ROOT / ".env.local"
    if env_path.exists():
        load_env_file(str(env_path))
    else:
        logging.warning(".env.local not found at %s — broker credentials may be missing", env_path)

    # Build store early so we can auto-detect start date.
    # Resolved through the shared seam, not a second ROOT/"data" literal: the
    # readers (chart/stream routes) honour $TRADEX_DATALAKE_ROOT, so a sync that
    # hardcoded ROOT/"data" would write bars into a lake the server never reads.
    store = ParquetStorage(Path(datalake_root()))

    # Auto-detect start date from store if not provided
    if args.start:
        try:
            start = datetime.strptime(args.start, "%Y-%m-%d")
        except ValueError as e:
            print(f"error: invalid start date: {e}")
            return 1
    else:
        # Default to 30 days ago — gap detection will skip symbols with full coverage
        start = end - timedelta(days=30)
        print(f"No --start provided. Syncing from: {start.date()} -> {end.date()}")
        print("(Gap detection will skip symbols with full coverage)")

    if end <= start:
        print(f"Nothing to sync — end date ({end.date()}) is before start ({start.date()})")
        return 0

    uncovered = {start.year, end.year} - NSE_HOLIDAY_YEARS
    if uncovered:
        print(f"error: no NSE holiday calendar for {sorted(uncovered)}; every exchange "
              "holiday would read as a missing session. Add the year to "
              "tradex_domain.market_calendar first.")
        return 1

    broker_name = args.broker
    if broker_name == "auto":
        broker_name = "upstox" if (end - start).days <= 30 else "dhan"

    from tradex_brokers import DhanBroker, PaperBroker, UpstoxBroker

    broker: PaperBroker | DhanBroker | UpstoxBroker
    if args.dry_run:
        broker = PaperBroker()
        logging.info("connected: paper (dry-run)")
    else:
        # One broker owns the whole run: the venues' bars are close but not
        # identical, so there is no per-symbol failover (see the Dhan-only
        # sync design, 2026-09-22). auto only chooses before the run starts.
        from tradex_domain import BrokerId

        candidates = [broker_name]
        if args.broker == "auto" and BrokerId(broker_name.upper()) is BrokerId.UPSTOX:
            candidates.append("dhan")
        for attempt, name in enumerate(candidates):
            try:
                broker = build_broker_from_env(name)
                broker.connect()
                broker_name = name
                logging.info("connected: %s", name)
                break
            except Exception as e:
                if attempt == len(candidates) - 1:
                    print(f"error: {name} unavailable: {e}")
                    return 1
                logging.warning("%s unavailable (%s) — using %s", name, e, candidates[-1])

    # Load universe
    instruments = load_universe(args.universe)
    only = {s.strip().upper() for s in args.only_symbols.split(",") if s.strip()}
    skip = {s.strip().upper() for s in args.skip_symbols.split(",") if s.strip()}
    unknown = only - {i.symbol for i in instruments}
    if unknown:
        print(f"error: not in {args.universe}: {sorted(unknown)}")
        return 1
    instruments = [
        i for i in instruments
        if i.symbol not in skip and (not only or i.symbol in only)
    ]
    if not instruments:
        print("error: no instruments selected")
        return 1
    if not args.dry_run:
        from tradex_market_data.symbol_resolve import resolve_universe_symbols
        resolved = resolve_universe_symbols(broker, instruments)
        if resolved.renamed:
            print(f"Renamed:  {resolved.renamed[:10]}")
        if resolved.quarantine:
            print(f"Quarantine ({len(resolved.quarantine)}): {resolved.quarantine[:10]}")
        instruments = resolved.ok
    print(f"Universe: {args.universe} ({len(instruments)} instruments)")
    print(f"Window:   {start.date()} -> {end.date()} ({args.timeframe})")

    from tradex_domain.market_calendar import NSE_HOLIDAYS
    from tradex_market_data.parallel_fetcher import default_workers
    from tradex_market_data.sync_service import SyncConfig, SyncService

    svc = SyncService(
        broker, store,
        SyncConfig(
            timeframe=args.timeframe,
            batch_size=args.batch_size,
            max_workers=args.workers or default_workers(broker_name),
            min_gap_stamps=args.min_gap_stamps,
            tail_days=args.tail_days,
            include_open_stamps=not args.no_open_stamps,
            budget_seconds=args.budget,
            initial_backoff_s=args.backoff_base,
        ),
        broker_name=broker_name,
    )

    if args.skip_existing:
        # converge scans, fetches only the holes, and re-scans until clean or
        # the budget is spent — one path, bounded, instead of a bare fetch.
        result = svc.converge(instruments, start, end, holidays=NSE_HOLIDAYS)
        if result.under_floored:
            print(f"  Under floor ({args.min_gap_stamps} stamps): "
                  f"{len(result.under_floored)} symbols — lower --min-gap-stamps "
                  f"to fetch them")
    else:
        result = svc.sync(instruments, start, end, holidays=NSE_HOLIDAYS)

    print("\nSync complete:")
    print(f"  Requested: {result.requested}")
    print(f"  Fetched:   {result.fetched}")
    print(f"  Written:   {result.written} rows")
    print(f"  Elapsed:   {result.elapsed_s:.0f}s")
    if args.skip_existing:
        print(f"  Converged: {result.converged}")
    if result.skipped:
        print(f"  Skipped:   {len(result.skipped)} (no data)")
    if result.failed:
        print(f"  Failed:    {len(result.failed)} symbols")
        print(f"  Examples:  {list(result.failed)[:5]}")

    if args.dry_run:
        return 0
    if args.skip_existing:
        return 0 if result.converged and not result.failed else 1
    return 0 if not result.failed and not result.resumable else 1


def cmd_watch(args: object) -> None:
    """Watch live quotes for an instrument."""
    from tradex_domain import Equity
    from tradex_domain.value_objects import InstrumentId
    from tradex_runtime.session import TradingSession

    instrument_id = getattr(args, "instrument", "")
    count = getattr(args, "count", 10)

    session = TradingSession.paper()
    session.start()

    iid = InstrumentId.parse(instrument_id)
    instrument = Equity.of(iid.exchange, iid.underlying)
    print(f"Watching {instrument_id} (showing {count} quotes)...")
    print("-" * 50)

    try:
        for i in range(count):
            try:
                quote = session.broker.get_quote(instrument)
                if quote:
                    print(f"  LTP: {quote.ltp}")
                else:
                    print(f"  No quote available (attempt {i+1}/{count})")
            except Exception as e:
                print(f"  Error: {e}")
            if i < count - 1:
                import time
                time.sleep(1)
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        session.stop()


__all__ = ["main", "run_cli"]


if __name__ == "__main__":  # python -m tradex_interfaces.cli serve ...
    raise SystemExit(main())
