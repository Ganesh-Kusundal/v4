"""The strategy brain's walk-forward evolution loop.

History is cut into a training span, rolling slices and a holdout (calendar
days). On slice *k* the rule set in force trades (warm from the bars before the
slice); that result, chained by return from the starting capital, is the only
reported performance. A proposer suggests up to ``max_proposals`` typed diffs,
each valid and untried one is run on the same slice at 1x and 2x costs, and the
best that passes :func:`adopts` becomes the version in force for slice *k + 1*.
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
from tradex_analytics.research_validity import deflated_sharpe, param_stability_share_of_grid
from tradex_analytics.validation_report import TradeValidationReport
from tradex_application.backtest_runs import warmup_for
from tradex_domain import Candle, Timeframe
from tradex_domain.rule_set import (
    MENU,
    STRATEGY_PARAM_GRIDS,
    FieldSpec,
    RuleDiff,
    RuleSet,
    RuleSetError,
    apply_diff,
)
from tradex_execution.brain_ledger import BrainLedger
from tradex_execution.validation_report_store import ValidationReportStore

from tradex_replay.optimization import grid_search
from tradex_replay.validation import generate_validation_report_by_date
from tradex_replay.walk_forward import group_by_date, iter_oos_segments_by_date

#: Strategies that declare a stop, so ``risk_fraction`` sizes them; the rest
#: size without it and the proposer is not offered it.
SIZES_BY_RISK = frozenset({"bracket_breakout"})

LoadBars = Callable[[Sequence[str], str, datetime, datetime], list[Candle]]
#: ``run_fn(rule_set, bars, warmup=())`` -> a ``BacktestResult``.
RunFn = Callable[..., Any]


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


def _menu(strategy_id: str) -> Mapping[str, FieldSpec]:
    drop = {"strategy_id"} | (set() if strategy_id in SIZES_BY_RISK else {"risk_fraction"})
    return {k: v for k, v in MENU.items() if k not in drop}


def neighbour_proposer(context: ProposalContext) -> Sequence[Proposal]:
    """One tunable param one grid step away: params by name, lower before upper, untried only."""
    rule_set, seen = context.rule_set, {t["rule_hash"] for t in context.tried}
    out: list[Proposal] = []
    for name, grid in sorted(STRATEGY_PARAM_GRIDS[rule_set.strategy_id].items()):
        at = grid.index(rule_set.params[name])
        for step in (at - 1, at + 1):
            if not 0 <= step < len(grid):
                continue
            diff = RuleDiff({f"params.{name}": grid[step]})
            if apply_diff(rule_set, diff).rule_hash in seen:
                continue
            out.append(Proposal(
                diagnosis=f"net P&L {context.diagnostics['scorecard']['net_pnl']:g}",
                hypothesis=f"params.{name} {grid[at]} -> {grid[step]}",
                diff=diff,
            ))
    return out[: context.max_proposals]


def _window(start: date, end: date) -> tuple[datetime, datetime]:
    return datetime.combine(start, time.min), datetime.combine(end, time.max)


def _scorecard(result: Any, bars: Sequence[Candle]) -> dict[str, Any]:
    return build_diagnostics(result, bars).to_dict()["scorecard"]


def run_cycle(
    ledger: BrainLedger,
    run_id: str,
    index: int,
    *,
    config: BrainConfig,
    load_bars: LoadBars,
    run_fn: RunFn,
    stress_run_fn: RunFn,
    proposer: Proposer,
) -> CycleOutcome:
    """Slice *index*, in the order of the spec's sequence diagram (8.2)."""
    start, end = slices(config)[index]
    versions = ledger.versions(run_id)
    rule_set = versions[-1]
    grid_max = {k: max(v) for k, v in STRATEGY_PARAM_GRIDS[rule_set.strategy_id].items()}
    pad = warmup_for(rule_set.strategy_id, {**rule_set.params, **grid_max},
                     Timeframe(config.timeframe))
    loaded = load_bars(config.symbols, config.timeframe, *_window(start - pad, end))
    split = next((i for i, b in enumerate(loaded) if b.timestamp.date() >= start), len(loaded))
    count = warmup_bar_count(rule_set.strategy_id, rule_set.params, len(config.symbols))
    warm, bars = loaded[max(0, split - count):split], loaded[split:]

    # The version in force: the reported performance.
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
    context = ProposalContext(rule_set, diagnostics, tuple(tried), _menu(rule_set.strategy_id),
                              config.max_proposals)
    candidates: list[tuple[str, RuleSet, Mapping[str, Any], bool, str]] = []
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
            outside = [k for k in proposal.diff.changes if k.split(".")[0] not in context.menu]
            if outside:
                raise RuleSetError(f"{outside} not in this run's menu")
            candidate = apply_diff(rule_set, proposal.diff)
        except RuleSetError as exc:
            ledger.record_proposal(cycle_id, **record, status="invalid", reason=str(exc))
            continue
        if candidate.rule_hash in seen:
            ledger.record_proposal(cycle_id, **record, status="repeated",
                                   reason="this rule set was already tried in this run",
                                   rule_hash=candidate.rule_hash)
            continue
        seen.add(candidate.rule_hash)
        proposal_id = ledger.record_proposal(cycle_id, **record, status="tested", reason="",
                                             rule_hash=candidate.rule_hash)
        at_1x = run_fn(candidate, bars, warmup=warm)
        card, card_2x = _scorecard(at_1x, bars), _scorecard(stress_run_fn(candidate, bars,
                                                                          warmup=warm), bars)
        ledger.record_test(proposal_id, card, at_1x.sharpe, stress_scorecard=card_2x)
        ok, reason = adopts(scorecard, card, card_2x, min_round_trips=config.min_round_trips)
        candidates.append((proposal_id, candidate, card, ok, reason))

    passing = [c for c in candidates if c[3]]
    best = max(passing, key=lambda c: c[2]["net_pnl"]) if passing else None  # first on a tie
    for proposal_id, _, _, ok, reason in candidates:
        if best is not None and proposal_id == best[0]:
            ledger.set_proposal_status(proposal_id, "adopted", reason)
        elif ok:
            ledger.set_proposal_status(proposal_id, "rejected",
                                       f"passed, but {best[0] if best else ''} earned more")
        else:
            ledger.set_proposal_status(proposal_id, "rejected", reason)
    if best is not None:
        ledger.adopt(run_id, best[1], best[0])
    return replace(outcome, tested=len(candidates),
                   adopted=best[1].version if best is not None else None)


def run_brain(
    ledger: BrainLedger,
    config: BrainConfig,
    rule_set: RuleSet,
    *,
    load_bars: LoadBars,
    run_fn: RunFn,
    stress_run_fn: RunFn,
    proposer: Proposer,
    on_cycle: Callable[[CycleOutcome], None] | None = None,
) -> str:
    """Every slice in order, until the last or until the run is out; returns the run id.

    *rule_set* should carry the strategy's full params, so the neighbour step and
    the warm-up see every lookback.
    """
    run_id = ledger.create_run(asdict(config), rule_set)
    for index in range(len(slices(config))):
        outcome = run_cycle(ledger, run_id, index, config=config, load_bars=load_bars,
                            run_fn=run_fn, stress_run_fn=stress_run_fn, proposer=proposer)
        if on_cycle is not None:
            on_cycle(outcome)
        if outcome.out:
            return run_id
    ledger.set_state(run_id, "finished")
    return run_id


def final_validation(
    ledger: BrainLedger,
    run_id: str,
    *,
    config: BrainConfig,
    load_bars: LoadBars,
    run_fn: RunFn,
    stress_run_fn: RunFn,
    store: ValidationReportStore,
) -> TradeValidationReport:
    """The version in force, once, through the six-criterion gate on the holdout.

    One fold: train on the bars of the ``train_days`` calendar days before the
    holdout, score on the holdout (both counted in trading days with bars, which
    is what the entry point counts). The deflated Sharpe deflates the holdout
    Sharpe against every candidate Sharpe the run recorded plus itself; the
    stability share comes from the parameter grid on the training span.
    """
    state = (ledger.get_run(run_id) or {}).get("state")
    if state != "finished" and state != "validated":  # a validated run fails on the claim
        raise ValueError(f"run {run_id} is {state}; only a finished run is validated")
    ledger.mark_holdout_used(run_id)  # before any holdout bar is read
    rule_set = ledger.versions(run_id)[-1]
    h_start, h_end = holdout(config)
    data = load_bars(config.symbols, config.timeframe,
                     *_window(h_start - timedelta(days=config.train_days), h_end))
    by_date, dates = group_by_date(data)
    train_days = sum(1 for d in dates if d < h_start)
    test_days = len(dates) - train_days
    warm = warmup_bar_count(rule_set.strategy_id, rule_set.params, len(config.symbols))
    run, stress = params_runner(run_fn, rule_set), params_runner(stress_run_fn, rule_set)

    train = [bar for d in dates[:train_days] for bar in by_date[d]]
    grid = {k: list(v) for k, v in STRATEGY_PARAM_GRIDS[rule_set.strategy_id].items()}
    trials = grid_search(grid, lambda params: run({**rule_set.params, **params}, train))
    stability = param_stability_share_of_grid(
        [r.score for r in trials.results], total_cells=trials.total_combinations
    )
    # The walk forward's own holdout run (memoised), so its Sharpe is the one judged.
    holdout_sharpe = 0.0
    for _, segment in iter_oos_segments_by_date(by_date, dates, train_days=train_days,
                                                test_days=test_days, warmup_bars=warm):
        holdout_sharpe = run(dict(rule_set.params), segment.oos_input).sharpe
    deflated = deflated_sharpe([*ledger.trial_sharpes(run_id), holdout_sharpe],
                               observed=holdout_sharpe)
    report = generate_validation_report_by_date(
        data,
        strategy_id=rule_set.strategy_id,
        parameters={k: v for k, v in rule_set.to_dict().items() if k != "version"},
        run_fn=run,
        optimize_fn=lambda _train: dict(rule_set.params),
        stress_run_fn=stress,
        deflated_sharpe=deflated.value if deflated is not None else None,
        param_stability_share_of_grid=stability,
        train_days=train_days,
        test_days=test_days,
        warmup_bars=warm,
        report_id=f"{run_id}-holdout",
        store=store,
    )
    ledger.set_state(run_id, "validated")
    return report
