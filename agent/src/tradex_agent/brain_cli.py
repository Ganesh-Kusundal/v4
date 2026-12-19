"""``tradex-brain``: the strategy brain's command line.

``validate`` runs one strategy's parameter grid through the existing
six-criterion gate (``tradex_replay.validation``) over lake bars, prints the
criteria and the verdict, and stores the report. ``run`` walks the evolution
loop (``tradex_replay.brain``) over lake bars into the brain ledger, then
validates the version in force once on the holdout. Exit code 0 only if the
report passed. ``worker`` runs the jobs Brain Lab queues (manual mode), one step
each, with the same step functions.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import time as clock
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any, TextIO

from tradex_analytics import (
    COST_STRESS_MULTIPLIER,
)
from tradex_analytics.validation_report import rehydrate_report
from tradex_domain import Candle
from tradex_domain.constants import DEFAULT_SQUARE_OFF
from tradex_domain.paths import default_runtime_dir
from tradex_domain.rule_set import STRATEGY_PARAM_GRIDS, RuleSet
from tradex_domain.selector import DailyWatchlist, SelectorSpec
from tradex_domain.universe import load_universe
from tradex_execution.brain_ledger import BrainLedger
from tradex_execution.validation_report_store import ValidationReportStore
from tradex_market_data.intraday_selector import select_intraday_watchlists
from tradex_market_data.paths import datalake_root
from tradex_replay.brain import (
    BrainConfig,
    CycleOutcome,
    LoadBars,
    Proposer,
    RunFn,
    holdout,
    neighbour_proposer,
    run_brain,
)
from tradex_replay.brain_final import final_validation
from tradex_replay.brain_worker import recover_interrupted, run_job
from tradex_replay.validation import (
    ValidationRunError,
)
from tradex_replay.walk_forward import WalkForwardFoldError

from tradex_agent.brain_reviewer import model_proposer, replay_proposer
from tradex_agent.brain_runs import full_params, load_bars, make_run_fn
from tradex_agent.brain_validate import NoLakeBars, NoVerdict, validate_rules
from tradex_agent.llm import AgentConfigError, configured_provider, get_chat_model

#: Spec section 9: the limit every run summary states.
SURVIVORSHIP = (
    "survivorship: the universe is today's index membership, so early years are "
    "flattered; fixing it needs historical membership, which the app does not have"
)


def default_brain_db() -> Path:
    """The brain's own SQLite file: reports here, and the brain ledger beside them."""
    return default_runtime_dir() / "brain" / "brain.sqlite"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="tradex-brain")
    commands = parser.add_subparsers(dest="command", required=True)
    validate = commands.add_parser("validate", help="run the six-criterion gate on lake bars")
    validate.add_argument("--strategy", required=True, choices=sorted(STRATEGY_PARAM_GRIDS))
    validate.add_argument("--symbols", required=True, help="comma separated NSE symbols")
    validate.add_argument("--timeframe", required=True)
    validate.add_argument("--from", dest="start", required=True, type=date.fromisoformat)
    validate.add_argument("--to", dest="end", required=True, type=date.fromisoformat)
    validate.add_argument(
        "--train-days", type=int, default=250, help="training window, in trading days"
    )
    validate.add_argument("--test-days", type=int, default=65, help="test window, in trading days")
    validate.add_argument(
        "--db",
        type=Path,
        default=None,
        help="report store (default: the brain's own file). A passing report is visible "
        "to promotion only when this points at the session journal.",
    )
    run = commands.add_parser("run", help="walk the evolution loop, then validate on the holdout")
    run.add_argument("--strategy", required=True, choices=sorted(STRATEGY_PARAM_GRIDS))
    run.add_argument("--symbols", default=None, help="comma separated NSE symbols")
    run.add_argument("--universe", choices=["nifty500"], default=None,
                     help="named symbol universe (requires --selector)")
    run.add_argument("--selector", action="store_true",
                     help="enable dynamic intraday candidate selector")
    run.add_argument("--timeframe", default="5m")
    run.add_argument("--from", dest="start", required=True, type=date.fromisoformat)
    run.add_argument("--to", dest="end", required=True, type=date.fromisoformat)
    run.add_argument("--proposer", choices=["neighbour", "model"], default="neighbour",
                     help="model asks the chat model TRADEX_AGENT_PROVIDER selects")
    run.add_argument("--replay", metavar="RUN_ID", default=None,
                     help="re-parse the stored replies of this run in --db instead of "
                     "proposing (pass the same arguments as the original run)")
    run.add_argument("--no-square-off", action="store_true",
                     help="disable the 15:00 intraday square-off for swing/daily runs")
    run.add_argument("--db", type=Path, default=None,
                     help="ledger and report store (default: the brain's own file)")
    worker = commands.add_parser("worker", help="run the jobs Brain Lab queues")
    worker.add_argument("--db", type=Path, default=None,
                        help="ledger and report store (default: the brain's own file)")
    worker.add_argument("--once", action="store_true", help="handle at most one job, then exit")
    return parser


def _print_report(report: Any) -> None:
    for criterion in report.criteria:
        verdict = "PASS" if criterion.satisfied_by(report) else "FAIL"
        print(f"{verdict}  {criterion.describe()}  (value {criterion.value_of(report):g})")
    print(f"passed: {report.passed}")


def validate(args: argparse.Namespace) -> int:
    started = clock.monotonic()
    symbols = [s.strip() for s in args.symbols.split(",") if s.strip()]
    db = args.db or default_brain_db()
    try:
        report = validate_rules(
            RuleSet(strategy_id=args.strategy, params={}), symbols, args.timeframe,
            args.start, args.end, report_strategy_id=args.strategy, db=db,
            train_days=args.train_days, test_days=args.test_days, frozen=False,
        )
    except NoLakeBars as exc:
        print(exc)
        return 1
    except NoVerdict as exc:
        print(f"no verdict: {exc}")
        return 1
    _print_report(report)
    print(f"stored: report {report.report_id} in {db}")
    print(f"wall time: {clock.monotonic() - started:.1f}s")
    return 0 if report.passed else 1


def _lake_before(cutoff: date) -> LoadBars:
    """``load_bars`` that reads each day before *cutoff* (the holdout) per symbol
    from the lake once and serves repeats from memory; days from *cutoff* on
    are read when asked.
    """
    held_by_sym: dict[str, list[Candle]] = {}
    span_by_sym: dict[str, list[date]] = {}  # symbol -> [first, last] day held

    def fetch(symbols: Sequence[str], timeframe: str, lo: date, hi: date) -> None:
        loaded = load_bars(
            symbols, timeframe, datetime.combine(lo, time.min), datetime.combine(hi, time.max)
        )
        for bar in loaded:
            held_by_sym.setdefault(bar.instrument.symbol, []).append(bar)

    def load(
        symbols: Sequence[str], timeframe: str, start: datetime, end: datetime
    ) -> list[Candle]:
        lo, hi = start.date(), min(end.date(), cutoff - timedelta(days=1))
        if lo <= hi:
            # Batch symbols that share the exact same missing [fetch_lo, fetch_hi] range.
            missing_before: dict[tuple[date, date], list[str]] = {}
            missing_after: dict[tuple[date, date], list[str]] = {}
            for sym in symbols:
                span = span_by_sym.get(sym)
                if span is None:
                    missing_before.setdefault((lo, hi), []).append(sym)
                    span_by_sym[sym] = [lo, hi]
                else:
                    if lo < span[0]:
                        missing_before.setdefault((lo, span[0] - timedelta(days=1)), []).append(sym)
                        span[0] = lo
                    if hi > span[1]:
                        missing_after.setdefault((span[1] + timedelta(days=1), hi), []).append(sym)
                        span[1] = hi
            for (f_lo, f_hi), batch in missing_before.items():
                fetch(batch, timeframe, f_lo, f_hi)
            for (f_lo, f_hi), batch in missing_after.items():
                fetch(batch, timeframe, f_lo, f_hi)
            for sym in symbols:
                if sym in held_by_sym and (missing_before or missing_after):
                    held_by_sym[sym].sort(key=lambda b: b.timestamp)
        bars = [
            b
            for sym in symbols
            for b in held_by_sym.get(sym, ())
            if start <= b.timestamp <= end
        ]
        bars.sort(key=lambda b: b.timestamp)
        if end.date() >= cutoff:
            bars += load_bars(symbols, timeframe, max(start, datetime.combine(cutoff, time.min)),
                              end)
        return bars

    return load


def _print_cycle(c: CycleOutcome) -> None:
    card = c.scorecard
    adopted = 0 if c.adopted is None else 1
    print(f"cycle {c.index} {c.window[0]}..{c.window[1]} v{c.version} "
          f"net {card['net_pnl']:,.2f} dd {card['max_drawdown_pct']:.2f}% "
          f"trips {card['round_trips']} stitched dd {c.drawdown:.1%} "
          f"proposals {c.tested} tested, {adopted} adopted")


def run(args: argparse.Namespace) -> int:
    if args.symbols and args.universe:
        print("cannot combine --symbols and --universe")
        return 1
    if not args.symbols and not args.universe:
        print("provide --symbols or --universe nifty500 --selector")
        return 1
    if args.universe and not args.selector:
        print("--universe requires --selector")
        return 1
    started = clock.monotonic()
    proposer = neighbour_proposer
    if args.proposer == "model" and not args.replay:
        if configured_provider() in ("", "echo"):
            print("--proposer model needs a real provider: set TRADEX_AGENT_PROVIDER "
                  "(openai, anthropic or openrouter)")
            return 1
        try:
            proposer = model_proposer(get_chat_model())
        except AgentConfigError as exc:
            print(f"--proposer model: {exc}")
            return 1
    square_off = None if args.no_square_off else DEFAULT_SQUARE_OFF
    symbols = (
        tuple(e.symbol for e in load_universe(args.universe))
        if args.universe
        else tuple(s.strip() for s in args.symbols.split(",") if s.strip())
    )
    config = BrainConfig(
        symbols=symbols,
        timeframe=args.timeframe, start=args.start, end=args.end,
        square_off=square_off, universe=args.universe,
    )
    seed = RuleSet(
        strategy_id=args.strategy,
        params=full_params(args.strategy),
        selector=SelectorSpec() if args.selector else None,
    )
    watchlist_cache: dict[
        tuple[str, date, date, tuple[str, ...] | None], dict[date, DailyWatchlist]
    ] = {}
    run_fn = make_run_fn(
        capital=config.capital,
        square_off=square_off,
        universe_symbols=config.symbols if args.selector else None,
        watchlist_cache=watchlist_cache,
    )
    stress_fn = make_run_fn(
        capital=config.capital,
        cost_multiplier=COST_STRESS_MULTIPLIER,
        square_off=square_off,
        universe_symbols=config.symbols if args.selector else None,
        watchlist_cache=watchlist_cache,
    )

    def select_symbols(
        rule_set: RuleSet, pool: Sequence[str], start: date, end: date
    ) -> Sequence[str]:
        assert rule_set.selector is not None
        pool_key = tuple(pool)
        key = (rule_set.selector.selector_hash, start, end, pool_key)
        if key not in watchlist_cache:
            watchlist_cache[key] = select_intraday_watchlists(
                datalake_root(), rule_set.selector, start, end, symbols=pool_key
            )
        return sorted({s for wl in watchlist_cache[key].values() for s in wl.picks})

    selector_cb = select_symbols if args.selector else None
    load = _lake_before(holdout(config)[0])
    db = args.db or default_brain_db()
    db.parent.mkdir(parents=True, exist_ok=True)
    lock = _take_worker_lock(db)
    if lock is None:
        return 1
    ledger = store = report = None
    try:  # from here on, every exit releases the lock
        ledger = BrainLedger(db)
        store = ValidationReportStore(db, rehydrate=rehydrate_report)
        if args.replay:
            original = ledger.get_run(args.replay)
            if original is None:
                print(f"no run {args.replay} in {db}")
                return 1
            mismatch = _replay_mismatch(ledger, original, config, seed)
            if mismatch:
                print(f"--replay {args.replay}: {mismatch}")
                return 1
            proposer = replay_proposer(ledger, args.replay)
        # A replay run stores "replay", so no worker resumes it with the live model.
        run_id = run_brain(ledger, config, seed, load_bars=load, run_fn=run_fn,
                           stress_run_fn=stress_fn, proposer=proposer,
                           proposer_label="replay" if args.replay else None,
                           on_cycle=_print_cycle,
                           select_symbols=selector_cb)
        print(f"run {run_id} in {db}")
        if (ledger.get_run(run_id) or {}).get("state") == "out":
            print(f"out: the reported equity fell {config.max_drawdown:.0%} or more from its peak; "
                  "no final validation")
        else:
            report = final_validation(ledger, run_id, config=config, load_bars=load,
                                      run_fn=run_fn, stress_run_fn=stress_fn, store=store,
                                      select_symbols=selector_cb)
            _print_report(report)
    except (ValidationRunError, WalkForwardFoldError) as exc:
        print(f"no verdict: {exc}")
    finally:
        if ledger is not None:
            ledger.close()
        if store is not None:
            store.close()
        lock.close()  # releases the lock
    print(SURVIVORSHIP)
    print(f"wall time: {clock.monotonic() - started:.1f}s")
    return 0 if report is not None and report.passed else 1


def _replay_mismatch(
    ledger: BrainLedger, original: Mapping[str, Any], config: BrainConfig, seed: RuleSet
) -> str | None:
    """Why a replay of *original* with these arguments would not re-parse its replies."""
    stored = dict(original["config"])
    stored.setdefault("square_off", DEFAULT_SQUARE_OFF)
    stored.setdefault("universe", None)
    name = stored.pop("proposer", None) or next(  # runs from before the name was stored
        (p["source"] for p in ledger.proposals(original["run_id"])), "").removesuffix("_proposer")
    if name != "model":
        return f"its proposer was {name or 'unknown'}, so it has no model replies to re-parse"
    built = json.loads(json.dumps(asdict(config), default=str))
    seeds = ("seed ", seed.to_dict(), original["rule_set"])
    for where, mine, theirs in (("", built, stored), seeds):
        for key in [*mine, *(k for k in theirs if k not in mine)]:
            if mine.get(key) != theirs.get(key):
                return f"{where}{key} is {mine.get(key)!r} here but {theirs.get(key)!r} in that run"
    return None


_POLL_SECONDS = 1.0


def _proposer_for(name: str) -> Proposer:
    if name == "neighbour":
        return neighbour_proposer
    if name == "model":
        if configured_provider() in ("", "echo"):
            raise ValueError("the model proposer needs TRADEX_AGENT_PROVIDER set to a real "
                             "provider")
        return model_proposer(get_chat_model())
    if name == "replay":
        raise ValueError("a --replay run re-parses stored replies and cannot be resumed by a "
                         "worker; run the replay again from the CLI")
    raise ValueError(f"unknown proposer {name!r}")


def _runs_for(config: BrainConfig) -> tuple[RunFn, RunFn]:
    return (make_run_fn(capital=config.capital, square_off=config.square_off),
            make_run_fn(capital=config.capital, cost_multiplier=COST_STRESS_MULTIPLIER,
                        square_off=config.square_off))


def _take_worker_lock(db: Path) -> TextIO | None:
    """The ledger's exclusive lock, held by a worker or a ``run`` for its lifetime (steps
    of a run are not safe to interleave); ``None``, said aloud, when another holds it."""
    lock = open(f"{db}.worker.lock", "w")  # noqa: SIM115 - held until the caller closes it
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        print("another worker is running on this ledger")
        return None
    return lock


def worker(args: argparse.Namespace) -> int:
    """Claim, run, finish; a failed job is recorded and the loop goes on.

    One worker per ledger file, enforced by an exclusive lock held for the worker's
    lifetime: steps of one run are not safe to interleave, and the lock is what lets
    startup fail the jobs left running.
    """
    db = args.db or default_brain_db()
    db.parent.mkdir(parents=True, exist_ok=True)
    lock = _take_worker_lock(db)
    if lock is None:
        return 1
    ledger = store = None
    try:  # from here on, every exit releases the lock
        ledger = BrainLedger(db)
        store = ValidationReportStore(db, rehydrate=rehydrate_report)
        for job_id in recover_interrupted(ledger):
            print(f"{job_id}: interrupted: worker restarted", flush=True)
        while True:
            job = ledger.claim_next()
            if job is None:
                if args.once:
                    return 0
                clock.sleep(_POLL_SECONDS)
                continue
            error = run_job(ledger, job, load_bars=load_bars, runs_for=_runs_for,
                            proposer_for=_proposer_for, store=store)
            print(f"{job.job_id} {job.kind} {job.run_id or '-'}: {error or 'done'}", flush=True)
            if args.once:
                return 0 if error is None else 1
    finally:
        if ledger is not None:
            ledger.close()
        if store is not None:
            store.close()
        lock.close()  # releases the lock


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    return {"run": run, "worker": worker}.get(args.command, validate)(args)


if __name__ == "__main__":
    raise SystemExit(main())
