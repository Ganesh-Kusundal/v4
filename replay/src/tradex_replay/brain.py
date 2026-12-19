"""The strategy brain's walk-forward evolution loop.

History is cut into a training span, rolling slices and a holdout (calendar
days). On slice *k* the rule set in force trades (warm from the bars before the
slice); that result, chained by return from the starting capital, is the only
reported performance. A proposer suggests up to ``max_proposals`` typed diffs,
each valid and untried one is run on the same slice at 1x and 2x costs, and the
best that passes :func:`adopts` becomes the version in force for slice *k + 1*.
Each of those is a step function (:func:`start_run`, :func:`run_slice`,
:func:`test_proposal`, :func:`adopt_tested`, and ``brain_final.final_validation``); the
automatic :func:`run_brain` and the job worker call the same ones.
After the last slice, :func:`final_validation` runs the version in force once
through the six-criterion gate on the holdout. Every step is written to the
ledger (``tradex_execution.brain_ledger``); this module holds no SQL.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from tradex_analytics.diagnostics import build_diagnostics
from tradex_application.backtest_runs import warmup_for
from tradex_domain import Candle, Timeframe
from tradex_domain.constants import DEFAULT_SQUARE_OFF
from tradex_domain.rule_set import (
    MENU,
    SELECTOR_MENU,
    STRATEGY_PARAM_GRIDS,
    FieldSpec,
    RuleDiff,
    RuleSet,
    RuleSetError,
    apply_diff,
)
from tradex_execution.brain_ledger import BrainLedger

#: Strategies that declare a stop, so ``risk_fraction`` sizes them; the rest
#: size without it and the proposer is not offered it.
SIZES_BY_RISK = frozenset({"bracket_breakout", "ema_cross_long"})

LoadBars = Callable[[Sequence[str], str, datetime, datetime], list[Candle]]
#: ``run_fn(rule_set, bars, warmup=())`` -> a ``BacktestResult``.
RunFn = Callable[..., Any]
#: ``select_symbols(rule_set, pool, start, end)`` -> symbols needed for that window.
SelectSymbols = Callable[[RuleSet, Sequence[str], date, date], Sequence[str]]


@dataclass(frozen=True, kw_only=True)
class BrainConfig:
    symbols: tuple[str, ...]
    timeframe: str = "5m"
    start: date
    end: date
    train_days: int = 365
    slice_days: int = 95
    holdout_days: int = 180
    capital: Decimal = Decimal("1000000")
    max_drawdown: Decimal = Decimal("0.20")
    min_round_trips: int = 30
    max_proposals: int = 2
    square_off: str | None = DEFAULT_SQUARE_OFF
    universe: str | None = None


@dataclass(frozen=True)
class ProposalContext:
    rule_set: RuleSet
    diagnostics: Mapping[str, Any]  # ``Diagnostics.to_dict()`` of the in-force run on the slice
    tried: Sequence[Mapping[str, Any]]  # ``BrainLedger.tried``: the seed and every valid proposal
    menu: Mapping[str, FieldSpec]
    max_proposals: int = 2


@dataclass(frozen=True)
class Proposal:
    diagnosis: str
    hypothesis: str
    diff: RuleDiff
    prompt: str = ""
    reply: str = ""
    invalid: str = ""  # the proposer's reason this entry has no usable diff; logged, never run


Proposer = Callable[[ProposalContext], Sequence[Proposal]]


@dataclass(frozen=True)
class CycleOutcome:
    cycle_id: str
    index: int
    window: tuple[date, date]
    version: int  # the version in force on this slice
    scorecard: Mapping[str, Any]
    drawdown: float  # the reported (stitched) equity's peak-to-trough so far
    out: bool
    tested: int
    adopted: int | None  # the version adopted for the next slice, if any


def slices(config: BrainConfig) -> list[tuple[date, date]]:
    """The rolling slices, ends inclusive: from ``start + train_days`` to the day
    before the holdout, ``slice_days`` each, the last absorbing the remainder."""
    first = config.start + timedelta(days=config.train_days)
    days = (holdout(config)[0] - first).days
    count = days // config.slice_days
    if count < 1:
        raise ValueError(f"{config.start}..{config.end} leaves {days} day(s) for slices, "
                         f"need at least {config.slice_days}")
    starts = [first + timedelta(days=i * config.slice_days) for i in range(count)]
    ends = [s - timedelta(days=1) for s in starts[1:]] + [holdout(config)[0] - timedelta(days=1)]
    return list(zip(starts, ends, strict=True))


def holdout(config: BrainConfig) -> tuple[date, date]:
    """The last ``holdout_days`` calendar days, ends inclusive."""
    return config.end - timedelta(days=config.holdout_days - 1), config.end


def warmup_bar_count(strategy_id: str, params: Mapping[str, Any], symbols: int) -> int:
    """Warm-up bars for the longest lookback ``params`` or any grid value asks for,
    counting the interleaved bars of every symbol."""
    grid = STRATEGY_PARAM_GRIDS[strategy_id]
    lookback = max(int(v) for v in [*params.values(), *(x for xs in grid.values() for x in xs)])
    return (lookback + 1) * symbols


def params_runner(run_fn: RunFn, base: RuleSet) -> Callable[[dict[str, Any], Sequence[Any]], Any]:
    """The validation entry point's ``(params, bars)`` shape over *base*: no warm-up
    argument (it needs ``len(bars) + 1`` equity points), memoised per params and window."""
    memo: dict[tuple[Any, ...], Any] = {}

    def run(params: dict[str, Any], bars: Sequence[Any]) -> Any:
        key = (tuple(sorted(params.items())), len(bars),
               bars[0].timestamp if bars else None, bars[-1].timestamp if bars else None)
        if key not in memo:
            memo[key] = run_fn(replace(base, params=params), bars)
        return memo[key]

    return run


def adopts(
    current: Mapping[str, Any],
    candidate: Mapping[str, Any],
    candidate_at_2x: Mapping[str, Any],
    *,
    min_round_trips: int,
) -> tuple[bool, str]:
    """Whether a candidate replaces the version in force; the reason names the first rule failed."""
    pnl, now = candidate["net_pnl"], current["net_pnl"]
    if not pnl > now:
        return False, f"net P&L {pnl:g} is not above the version in force's {now:g}"
    dd, now_dd = abs(candidate["max_drawdown_pct"]), abs(current["max_drawdown_pct"])
    if dd > now_dd:
        return False, f"max drawdown {dd:g}% is worse than the version in force's {now_dd:g}%"
    if candidate["round_trips"] < min_round_trips:
        return False, f"{candidate['round_trips']} round trips, need at least {min_round_trips}"
    if not candidate_at_2x["net_pnl"] > 0:
        return False, f"net P&L at 2x costs {candidate_at_2x['net_pnl']:g} is not positive"
    return True, f"net P&L {pnl:g} beats {now:g}; every adoption rule holds"


def _menu(strategy_id: str, *, has_selector: bool = False) -> Mapping[str, FieldSpec]:
    drop = {"strategy_id"} | (set() if strategy_id in SIZES_BY_RISK else {"risk_fraction"})
    base = {k: v for k, v in MENU.items() if k not in drop}
    if has_selector:
        return {**base, **SELECTOR_MENU}
    return base


_DIAGNOSTIC_SWITCHES: Mapping[tuple[str, str], tuple[tuple[str, Any], ...]] = {
    ("gap", "large"): (("gap_max_pct", Decimal("2.0")),),
    ("vwap", "below"): (("vwap_side", "with"),),
    ("vol", "low"): (("min_rel_volume", Decimal("1.5")),),
    ("vix_regime", "high"): (("vix_max", Decimal("18")),),
    ("index_trend", "down"): (("index_trend_filter", "with"),),
    ("index_trend", "chop"): (("index_trend_filter", "with"),),
    ("trend", "chop"): (("regime_filter", "supertrend"),),
    ("exit_reason", "square_off"): (
        ("time_exit_bars", 15),
        ("entry_window", ("09:20", "13:30")),
    ),
    ("time", "open"): (("entry_window", ("09:45", "14:45")),),
    ("time", "close"): (("entry_window", ("09:20", "14:00")),),
}

_MENU_CANDIDATES: Mapping[str, tuple[Any, ...]] = {
    "entry_window": (
        ("09:20", "14:45"),
        ("09:30", "14:30"),
        ("09:45", "14:00"),
        ("09:20", "13:30"),
    ),
    "gap_max_pct": (Decimal("1.0"), Decimal("2.0"), Decimal("3.0"), None),
    "min_rel_volume": (Decimal("1.0"), Decimal("1.5"), Decimal("2.0"), None),
    "loss_cooldown_bars": (0, 3, 6, 12),
    "time_exit_bars": (0, 10, 20, 30),
    "risk_fraction": (Decimal("0.005"), Decimal("0.01"), Decimal("0.015"), Decimal("0.02")),
    "vix_max": (Decimal("15"), Decimal("18"), Decimal("22"), None),
    "min_breadth_pct": (Decimal("30"), Decimal("50"), Decimal("70"), None),
    "selector.top_k": (3, 5, 8, 10),
    "selector.rel_vol_min": (Decimal("1.0"), Decimal("1.5"), Decimal("2.0"), None),
    "selector.gap_max_pct": (Decimal("2.0"), Decimal("3.0"), Decimal("5.0"), None),
    "selector.close_pos_min": (Decimal("0.5"), Decimal("0.7"), None),
}


def _menu_values(name: str, spec: FieldSpec) -> Sequence[Any]:
    if spec.kind == "choice":
        return spec.choices
    if name in _MENU_CANDIDATES:
        return _MENU_CANDIDATES[name]
    if spec.kind == "number":
        vals: list[Any] = [v for v in (spec.low, spec.high) if v is not None]
        if spec.off_allowed:
            vals.append(None)
        return vals
    return ()


def _try_propose(
    rule_set: RuleSet,
    diff: RuleDiff,
    seen: set[str],
    menu: Mapping[str, FieldSpec],
    diagnosis: str,
    hypothesis: str,
    out: list[Proposal],
) -> None:
    if "risk_fraction" in diff.changes and rule_set.strategy_id not in SIZES_BY_RISK:
        return
    if (
        rule_set.selector is not None
        and "entry_window" in diff.changes
        and len(diff.changes) == 1
    ):
        scan = rule_set.selector.scan_time
        old_eff = (max(rule_set.entry_window[0], scan), rule_set.entry_window[1])
        new_w = diff.changes["entry_window"]
        new_eff = (max(new_w[0], scan), new_w[1])
        if new_eff == old_eff:
            return
    if not all(k in menu or (k.startswith("params.") and "params" in menu) for k in diff.changes):
        return
    try:
        candidate = apply_diff(rule_set, diff)
    except RuleSetError:
        return
    if candidate.rule_hash in seen:
        return
    seen.add(candidate.rule_hash)
    out.append(Proposal(diagnosis=diagnosis, hypothesis=hypothesis, diff=diff))


def neighbour_proposer(context: ProposalContext) -> Sequence[Proposal]:
    """Diagnostic-targeted switches, then ``params.*`` grid neighbours, then menu switches."""
    rule_set = context.rule_set
    seen = {t["rule_hash"] for t in context.tried}
    out: list[Proposal] = []
    limit = context.max_proposals
    if limit <= 0:
        return []
    scorecard_pnl = context.diagnostics.get("scorecard", {}).get("net_pnl", 0)

    bad_rows = sorted(
        (r for r in context.diagnostics.get("rows", ()) if r.get("net_pnl", 0) < 0),
        key=lambda r: (r["net_pnl"], r["dimension"], r["bucket"]),
    )
    for row in bad_rows:
        for field, value in _DIAGNOSTIC_SWITCHES.get((row["dimension"], row["bucket"]), ()):
            _try_propose(
                rule_set,
                RuleDiff({field: value}),
                seen,
                context.menu,
                f"{row['dimension']}={row['bucket']} net P&L {row['net_pnl']:g}",
                f"{field} -> {value}",
                out,
            )
            if len(out) >= limit:
                return out[:limit]

    if "params" in context.menu:
        for name, grid in sorted(STRATEGY_PARAM_GRIDS[rule_set.strategy_id].items()):
            if name not in rule_set.params or rule_set.params[name] not in grid:
                continue
            at = grid.index(rule_set.params[name])
            for step in (at - 1, at + 1):
                if not 0 <= step < len(grid):
                    continue
                _try_propose(
                    rule_set,
                    RuleDiff({f"params.{name}": grid[step]}),
                    seen,
                    context.menu,
                    f"net P&L {scorecard_pnl:g}",
                    f"params.{name} {grid[at]} -> {grid[step]}",
                    out,
                )
                if len(out) >= limit:
                    return out[:limit]

    for name, spec in context.menu.items():
        if name in ("strategy_id", "params"):
            continue
        for value in _menu_values(name, spec):
            _try_propose(
                rule_set,
                RuleDiff({name: value}),
                seen,
                context.menu,
                f"net P&L {scorecard_pnl:g}",
                f"{name} -> {value}",
                out,
            )
            if len(out) >= limit:
                return out[:limit]

    return out[:limit]


def _window(start: date, end: date) -> tuple[datetime, datetime]:
    return datetime.combine(start, time.min), datetime.combine(end, time.max)


def _scorecard(result: Any, bars: Sequence[Candle]) -> dict[str, Any]:
    return build_diagnostics(result, bars).to_dict()["scorecard"]


def _slice_bars(
    config: BrainConfig,
    rule_set: RuleSet,
    index: int,
    load_bars: LoadBars,
    *,
    select_symbols: SelectSymbols | None = None,
) -> tuple[list[Candle], list[Candle]]:
    """``(warm, bars)`` of slice *index*: one read of the slice plus a warm-up pad."""
    start, end = slices(config)[index]
    active = (
        tuple(select_symbols(rule_set, config.symbols, start, end))
        if select_symbols is not None and rule_set.selector is not None
        else config.symbols
    )
    if not active:
        return [], []
    grid_max = {k: max(v) for k, v in STRATEGY_PARAM_GRIDS[rule_set.strategy_id].items()}
    pad = warmup_for(rule_set.strategy_id, {**rule_set.params, **grid_max},
                     Timeframe(config.timeframe))
    loaded = load_bars(active, config.timeframe, *_window(start - pad, end))
    split = next((i for i, b in enumerate(loaded) if b.timestamp.date() >= start), len(loaded))
    count = warmup_bar_count(rule_set.strategy_id, rule_set.params, len(active))
    return loaded[max(0, split - count):split], loaded[split:]


def _state(ledger: BrainLedger, run_id: str) -> str | None:
    return (ledger.get_run(run_id) or {}).get("state")


def proposer_name(proposer: Proposer) -> str:
    """The name a run stores so a worker can rebuild its proposer: ``neighbour``, ``model``."""
    return getattr(proposer, "__name__", "proposer").removesuffix("_proposer")


def start_run(ledger: BrainLedger, config: BrainConfig, rule_set: RuleSet, *, proposer: str) -> str:
    """A new ``running`` run with everything a later step needs; a bad window raises
    before any row is written. *rule_set* should carry the strategy's full params."""
    slices(config)
    return ledger.create_run({**asdict(config), "proposer": proposer}, rule_set)


def run_slice(
    ledger: BrainLedger,
    run_id: str,
    *,
    config: BrainConfig,
    load_bars: LoadBars,
    run_fn: RunFn,
    proposer: Proposer,
    select_symbols: SelectSymbols | None = None,
) -> CycleOutcome:
    """The next slice (spec 8.2): adopt the previous slice's best tested proposal, trade
    the version in force on this slice (the reported performance), check the stitched
    drawdown, and record the proposer's suggestions as ``proposed``, ``invalid`` or
    ``repeated``. Nothing is tested here; :func:`test_proposal` does that."""
    if _state(ledger, run_id) != "running":
        raise ValueError(f"run {run_id} is {_state(ledger, run_id)}, not running")
    _refuse_if_out(ledger, run_id, config=config)
    index = len(ledger.cycles(run_id))
    if index >= len(slices(config)):
        raise ValueError(f"run {run_id}: every slice has run")
    adopt_tested(ledger, run_id, config=config)
    _discard_untested(ledger, run_id, "not tested before the next slice")
    rule_set = ledger.versions(run_id)[-1]
    start, end = slices(config)[index]
    warm, bars = _slice_bars(
        config, rule_set, index, load_bars, select_symbols=select_symbols
    )
    if not bars or not warm:
        # Trading nothing would "test" and reject proposals on nothing, then burn the holdout.
        error = (f"no bars for {', '.join(config.symbols)} "
                 f"{'from' if bars else 'before'} {start} (slice {index}): not in the lake?")
        ledger.set_state(run_id, "failed", error=error)
        raise ValueError(error)

    result = run_fn(rule_set, bars, warmup=warm)
    diagnostics = build_diagnostics(result, bars).to_dict()
    scorecard = diagnostics["scorecard"]
    previous = ledger.cycles(run_id)
    level = previous[-1]["equity_end"] if previous else float(config.capital)
    peak = previous[-1]["equity_peak"] if previous else float(config.capital)
    drawdown = previous[-1]["drawdown"] if previous else 0.0
    curve = result.equity_curve
    for value in curve[1:]:
        point = level * value / curve[0]
        peak = max(peak, point)
        drawdown = max(drawdown, (peak - point) / peak)
    if len(curve) > 1:
        level = level * curve[-1] / curve[0]
    cycle_id = ledger.record_cycle(
        run_id, index, (start, end), rule_set.version, scorecard, diagnostics,
        equity_end=level, equity_peak=peak, drawdown=drawdown,
    )
    outcome = CycleOutcome(cycle_id, index, (start, end), rule_set.version, scorecard,
                           drawdown, out=False, tested=0, adopted=None)
    if drawdown >= float(config.max_drawdown):
        ledger.set_state(run_id, "out")
        return replace(outcome, out=True)

    tried = ledger.tried(run_id)
    seen = {t["rule_hash"] for t in tried}
    context = ProposalContext(
        rule_set,
        diagnostics,
        tuple(tried),
        _menu(rule_set.strategy_id, has_selector=rule_set.selector is not None),
        config.max_proposals,
    )
    for n, proposal in enumerate(proposer(context)):
        record = dict(
            source=getattr(proposer, "__name__", "proposer"), prompt=proposal.prompt,
            reply=proposal.reply, diagnosis=proposal.diagnosis,
            hypothesis=proposal.hypothesis, diff=dict(proposal.diff.changes),
        )
        try:
            if proposal.invalid:
                raise RuleSetError(proposal.invalid)
            if n >= config.max_proposals:
                raise RuleSetError(f"over the limit of {config.max_proposals} proposals")
            outside = [
                k for k in proposal.diff.changes
                if k not in context.menu and not (k.startswith("params.") and "params" in context.menu)
            ]
            if outside:
                raise RuleSetError(f"{outside} not in this run's menu")
            candidate = apply_diff(rule_set, proposal.diff)
        except RuleSetError as exc:
            ledger.record_proposal(cycle_id, **record, status="invalid", reason=str(exc))
            continue
        repeated = candidate.rule_hash in seen
        seen.add(candidate.rule_hash)
        ledger.record_proposal(
            cycle_id, **record, status="repeated" if repeated else "proposed",
            reason="this rule set was already tried in this run" if repeated else "",
            rule_hash=candidate.rule_hash,
        )
    return outcome


def _candidate(ledger: BrainLedger, run_id: str, proposal: Mapping[str, Any],
               version: int) -> RuleSet:
    """The rule set a stored proposal produces from the version it was proposed against."""
    candidate = apply_diff(ledger.versions(run_id)[version - 1], RuleDiff(proposal["diff"]))
    if candidate.rule_hash != proposal["rule_hash"]:
        raise ValueError(f"proposal {proposal['proposal_id']} no longer rebuilds its rule set")
    return candidate


def test_proposal(
    ledger: BrainLedger,
    run_id: str,
    proposal_id: str,
    *,
    config: BrainConfig,
    load_bars: LoadBars,
    run_fn: RunFn,
    stress_run_fn: RunFn,
    select_symbols: SelectSymbols | None = None,
) -> None:
    """One ``proposed`` candidate of the latest slice on that slice at 1x and 2x costs:
    a test and a trial; status ``tested`` until :func:`adopt_tested` decides it."""
    proposal = next((p for p in ledger.proposals(run_id) if p["proposal_id"] == proposal_id),
                    None)
    if proposal is None:
        raise KeyError(proposal_id)
    if proposal["status"] != "proposed":
        raise ValueError(f"proposal {proposal_id} is {proposal['status']}; only a proposed "
                         "one is tested")
    cycle = ledger.cycles(run_id)[-1]
    if proposal["cycle_id"] != cycle["cycle_id"] or _state(ledger, run_id) != "running":
        raise ValueError(f"proposal {proposal_id}: its slice is no longer the one being decided")
    candidate = _candidate(ledger, run_id, proposal, cycle["version"])
    warm, bars = _slice_bars(
        config, candidate, cycle["index"], load_bars, select_symbols=select_symbols
    )
    at_1x = run_fn(candidate, bars, warmup=warm)
    card_2x = _scorecard(stress_run_fn(candidate, bars, warmup=warm), bars)
    ledger.record_tested(proposal_id, _scorecard(at_1x, bars), at_1x.sharpe,
                         stress_scorecard=card_2x)


test_proposal.__test__ = False  # type: ignore[attr-defined]  # a step, not a pytest test


def adopt_tested(ledger: BrainLedger, run_id: str, *, config: BrainConfig) -> int | None:
    """Decide the latest slice's ``tested`` proposals by :func:`adopts` and adopt the best
    passing one (the first on a tie) for the next slice; its version, or ``None``.
    Idempotent: once decided, nothing is ``tested``."""
    cycles = ledger.cycles(run_id)
    if not cycles:
        return None
    cycle = cycles[-1]
    tested = [p for p in ledger.proposals(run_id)
              if p["cycle_id"] == cycle["cycle_id"] and p["status"] == "tested"]
    decided = [(p, *adopts(cycle["scorecard"], p["trial"]["scorecard"],
                           p["trial"]["stress_scorecard"], min_round_trips=config.min_round_trips))
               for p in tested]
    passing = [d for d in decided if d[1]]
    best = max(passing, key=lambda d: d[0]["trial"]["scorecard"]["net_pnl"]) if passing else None
    candidate = _candidate(ledger, run_id, best[0], cycle["version"]) if best else None
    statuses = {
        p["proposal_id"]: ("adopted", reason) if best is not None and p is best[0] else
        ("rejected", reason if not ok else f"passed, but {best[0]['proposal_id']} earned more")
        for p, ok, reason in decided
    }
    ledger.decide(run_id, statuses, candidate, best[0]["proposal_id"] if best else None)
    return candidate.version if candidate is not None else None


def _discard_untested(ledger: BrainLedger, run_id: str, reason: str) -> None:
    """Manual mode: a proposal nobody tested before its slice closed is discarded."""
    left = {p["proposal_id"]: ("discarded", reason)
            for p in ledger.proposals(run_id) if p["status"] == "proposed"}
    if left:
        ledger.decide(run_id, left)


def _refuse_if_out(ledger: BrainLedger, run_id: str, *, config: BrainConfig) -> None:
    """A run whose last recorded slice broke the drawdown limit is ``out``, even if the
    process stopped before marking it: mark it now and refuse the step."""
    cycles = ledger.cycles(run_id)
    if cycles and cycles[-1]["drawdown"] >= float(config.max_drawdown):
        ledger.set_state(run_id, "out")
        raise ValueError(f"run {run_id} is out: the reported equity's drawdown reached "
                         f"{cycles[-1]['drawdown']:.1%}")


def finish_slices(ledger: BrainLedger, run_id: str, *, config: BrainConfig) -> None:
    """After the last slice: decide its tested proposals, discard the untested, and the
    run is ``finished`` (unless that slice broke the drawdown limit: then it is out)."""
    _refuse_if_out(ledger, run_id, config=config)
    adopt_tested(ledger, run_id, config=config)
    _discard_untested(ledger, run_id, "not tested before the final validation")
    ledger.set_state(run_id, "finished")


def run_brain(
    ledger: BrainLedger,
    config: BrainConfig,
    rule_set: RuleSet,
    *,
    load_bars: LoadBars,
    run_fn: RunFn,
    stress_run_fn: RunFn,
    proposer: Proposer,
    proposer_label: str | None = None,
    on_cycle: Callable[[CycleOutcome], None] | None = None,
    select_symbols: SelectSymbols | None = None,
) -> str:
    """Every step of a run in order, the same functions the worker calls one job at a
    time: each slice, each of its proposals tested, the adoption. Ends ``finished``,
    ``out``, or ``failed`` with the error kept (and re-raised). ``proposer_label`` is the
    name stored for a worker to rebuild the proposer (default: the proposer's own)."""
    run_id = start_run(ledger, config, rule_set,
                       proposer=proposer_label or proposer_name(proposer))
    try:
        for _ in slices(config):
            outcome = run_slice(ledger, run_id, config=config, load_bars=load_bars,
                                run_fn=run_fn, proposer=proposer,
                                select_symbols=select_symbols)
            if not outcome.out:
                proposed = [p["proposal_id"] for p in ledger.proposals(run_id)
                            if p["cycle_id"] == outcome.cycle_id and p["status"] == "proposed"]
                for proposal_id in proposed:
                    test_proposal(ledger, run_id, proposal_id, config=config,
                                  load_bars=load_bars, run_fn=run_fn,
                                  stress_run_fn=stress_run_fn,
                                  select_symbols=select_symbols)
                outcome = replace(outcome, tested=len(proposed),
                                  adopted=adopt_tested(ledger, run_id, config=config))
            if on_cycle is not None:
                on_cycle(outcome)
            if outcome.out:
                return run_id
        finish_slices(ledger, run_id, config=config)
    except Exception as exc:
        ledger.set_state(run_id, "failed", error=f"{type(exc).__name__}: {exc}")
        raise
    return run_id
