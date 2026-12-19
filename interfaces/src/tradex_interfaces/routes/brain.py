"""``/api/brain`` — read-only views of the strategy brain's ledger.

The loop (``tradex_replay.brain``) writes the ledger and the final validation
report; these routes only read them, so they compute nothing and import neither
the loop nor the report entry point. The ledger path is resolved per request, and
a missing file is an empty result: a GET never creates the file (opening an
existing one does run ``CREATE TABLE IF NOT EXISTS`` on both stores). The one POST
that queues a job may create the file; nothing else does.

The POSTs write a job row (or one proposal status) and return: the worker
(``tradex-brain worker``) does the computing. The ledger's ``ValueError`` on a bad
job is a 422, an unknown run, job or proposal is a 404, and discarding a proposal
that is not ``proposed`` is a 409, all through the app's error envelope.

Times are UTC epoch seconds; a date-only value (a window end, a config bound)
stays a ``YYYY-MM-DD`` string. The stored ``prompt`` and ``reply`` of a proposal
are not returned.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, model_serializer
from tradex_analytics import PROMOTION_CRITERIA
from tradex_domain.constants import DEFAULT_SQUARE_OFF
from tradex_domain.market_calendar import IST
from tradex_domain.paths import default_runtime_dir
from tradex_domain.rule_set import MENU, STRATEGY_PARAM_GRIDS
from tradex_execution.brain_jobs import Job
from tradex_execution.brain_ledger import BrainLedger
from tradex_execution.validation_report_store import ValidationReportStore

router = APIRouter(prefix="/api/brain", tags=["brain"])

SURVIVORSHIP_NOTE = "universe is today's index membership; earlier years are flattered"


class _Dto(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Scorecard(_Dto):
    net_pnl: float | None
    max_drawdown_pct: float | None
    win_rate: float | None
    expectancy: float | None
    profit_factor: float | None
    round_trips: int
    fees: float | None


class DiagnosticRowDto(_Dto):
    dimension: str
    bucket: str
    n: int
    wins: int
    net_pnl: float
    avg_win: float | None
    avg_loss: float | None
    fees: float
    worst_mae: float | None


class TrialDto(_Dto):
    scorecard: Scorecard
    stress_scorecard: Scorecard
    sharpe: float


class ProposalDto(_Dto):
    proposal_id: str
    source: str
    diagnosis: str
    hypothesis: str
    diff: dict[str, Any] | None
    status: str
    reason: str
    trial: TrialDto | None


class WindowDto(_Dto):
    start: str
    end: str


class CycleDto(_Dto):
    cycle_id: str
    index: int
    window: WindowDto
    version: int
    scorecard: Scorecard
    rows: list[DiagnosticRowDto]
    skipped_by_reason: dict[str, int]
    equity_end: float
    drawdown: float
    proposals: list[ProposalDto]


class CyclesResponse(_Dto):
    cycles: list[CycleDto]


class TriedDto(_Dto):
    cycle: int | None
    rule_hash: str
    diff: dict[str, Any] | None
    status: str
    reason: str
    net_pnl: float | None


class TriedResponse(_Dto):
    tried: list[TriedDto]


class RunSummary(_Dto):
    run_id: str
    strategy_id: str
    state: str
    started_at: int
    error: str | None
    cycles: int
    current_version: int
    promotable: bool


class RunsResponse(_Dto):
    runs: list[RunSummary]


class RuleSetDto(_Dto):
    """``RuleSet.to_dict()``: its decimals travel as strings, as the ledger stores them."""

    strategy_id: str
    params: dict[str, Any]
    side: str
    regime_filter: str
    vwap_side: str
    entry_window: list[str]
    gap_max_pct: str | None
    min_rel_volume: str | None
    loss_cooldown_bars: int
    time_exit_bars: int
    risk_fraction: str
    vix_max: str | None = None
    index_trend_filter: str = "off"
    min_breadth_pct: str | None = None
    version: int
    selector: dict[str, Any] | None = None

    @model_serializer(mode="wrap")
    def _serialize(self, handler: Any) -> dict[str, Any]:
        data = handler(self)
        if data.get("selector") is None:
            data.pop("selector", None)
        return data


class VersionDto(_Dto):
    version: int
    rule_hash: str
    rule_set: RuleSetDto


class RunConfigDto(_Dto):
    symbols: list[str]
    timeframe: str
    start: str
    end: str
    train_days: int
    slice_days: int
    holdout_days: int
    min_round_trips: int
    max_proposals: int


class HardRailsDto(_Dto):
    capital: float
    max_drawdown: float
    costs: str
    square_off: str


class EquityPoint(_Dto):
    time: int
    value: float


class CriterionDto(_Dto):
    name: str
    threshold: float
    value: float
    passed: bool


class FinalReportDto(_Dto):
    passed: bool
    criteria: list[CriterionDto]


class RunDetail(_Dto):
    run_id: str
    strategy_id: str
    state: str
    started_at: int
    finished_at: int | None
    wall_seconds: float | None
    error: str | None
    config: RunConfigDto
    hard_rails: HardRailsDto
    versions: list[VersionDto]
    equity: list[EquityPoint]
    holdout_used: bool
    final_report: FinalReportDto | None
    survivorship_note: str


class MenuFieldDto(_Dto):
    kind: str
    choices: list[str]
    low: float | None
    high: float | None
    off_allowed: bool


class MenuResponse(_Dto):
    menu: dict[str, MenuFieldDto]
    grids: dict[str, dict[str, list[Any]]]


class JobRequest(_Dto):
    kind: str
    run_id: str | None = None
    payload: dict[str, Any] = {}


class JobAccepted(_Dto):
    job_id: str


class JobDto(_Dto):
    job_id: str
    kind: str
    run_id: str | None
    state: str
    error: str | None
    created_at: str
    finished_at: str | None


class JobsResponse(_Dto):
    jobs: list[JobDto]


class DiscardResponse(_Dto):
    proposal_id: str
    status: str


def brain_db() -> Path:
    """The brain's SQLite file; the twin of ``tradex_agent.brain_cli.default_brain_db``
    (that module imports the loop, which nothing under ``interfaces`` may)."""
    return default_runtime_dir(create=False) / "brain" / "brain.sqlite"


@dataclass(frozen=True)
class _Brain:
    ledger: BrainLedger
    reports: ValidationReportStore


def _unused_rehydrate(_: dict[str, Any]) -> Any:
    raise RuntimeError("the brain routes read raw report rows; they never rehydrate")


def get_brain(db: Path = Depends(brain_db)) -> Iterator[_Brain | None]:
    """The ledger and report store over *db*, or ``None`` when it does not exist yet."""
    if not db.exists():
        yield None
        return
    ledger = BrainLedger(db)
    reports: ValidationReportStore | None = None
    try:
        reports = ValidationReportStore(db, rehydrate=_unused_rehydrate)
        yield _Brain(ledger, reports)
    finally:
        ledger.close()
        if reports is not None:
            reports.close()


def get_writable_ledger(db: Path = Depends(brain_db)) -> Iterator[BrainLedger]:
    """The ledger over *db*, created (with its directory) if it is not there yet."""
    db.parent.mkdir(parents=True, exist_ok=True)
    ledger = BrainLedger(db)
    try:
        yield ledger
    finally:
        ledger.close()


def _run_or_404(brain: _Brain | None, run_id: str) -> dict[str, Any]:
    run = brain.ledger.get_run(run_id) if brain is not None else None
    if run is None:
        raise HTTPException(status_code=404, detail="unknown run")
    return run


def _epoch(stamp: str) -> int:
    return int(datetime.fromisoformat(stamp).timestamp())


def _ist_midnight(day: date) -> int:
    return int(datetime.combine(day, time.min, tzinfo=IST).timestamp())


def _final_report(brain: _Brain, run_id: str, run: dict[str, Any]) -> FinalReportDto | None:
    # The id ``tradex_replay.brain.final_validation`` stores the holdout report under.
    wanted = f"{run_id}-holdout"
    for row in brain.reports.stored_rows(run["rule_set"]["strategy_id"]):
        if row.report_id == wanted:
            # Re-applies the promotion bar (the constants only; a route never builds a
            # report) to the stored metrics, as the store's own rehydration does.
            metrics: Any = SimpleNamespace(**row.as_report_kwargs())
            criteria = [
                CriterionDto(name=c.field, threshold=c.threshold, value=c.value_of(metrics),
                             passed=c.satisfied_by(metrics))
                for c in PROMOTION_CRITERIA
            ]
            return FinalReportDto(passed=all(c.passed for c in criteria), criteria=criteria)
    return None


@router.get("/runs", response_model=RunsResponse)
def list_runs(brain: _Brain | None = Depends(get_brain)) -> RunsResponse:
    if brain is None:
        return RunsResponse(runs=[])
    runs = []
    for run in reversed(brain.ledger.list_runs()):
        run_id = run["run_id"]
        report = _final_report(brain, run_id, run)
        runs.append(RunSummary(
            run_id=run_id, strategy_id=run["rule_set"]["strategy_id"], state=run["state"],
            started_at=_epoch(run["created_at"]), error=run["error"],
            cycles=len(brain.ledger.cycles(run_id)),
            current_version=brain.ledger.versions(run_id)[-1].version,
            promotable=report is not None and report.passed,
        ))
    return RunsResponse(runs=runs)


@router.get("/runs/{run_id}", response_model=RunDetail)
def get_run(run_id: str, brain: _Brain | None = Depends(get_brain)) -> RunDetail:
    run = _run_or_404(brain, run_id)
    assert brain is not None  # a run was found
    config = run["config"]
    cycles = brain.ledger.cycles(run_id)
    capital = float(config["capital"])
    first = cycles[0]["window"][0] if cycles else (
        date.fromisoformat(config["start"]) + timedelta(days=config["train_days"]))
    equity = [EquityPoint(time=_ist_midnight(first), value=capital)]
    equity += [EquityPoint(time=_ist_midnight(c["window"][1]), value=c["equity_end"])
               for c in cycles]
    raw_sq = config.get("square_off", DEFAULT_SQUARE_OFF)
    return RunDetail(
        run_id=run_id, strategy_id=run["rule_set"]["strategy_id"], state=run["state"],
        started_at=_epoch(run["created_at"]),
        finished_at=None if run["finished_at"] is None else _epoch(run["finished_at"]),
        wall_seconds=run["wall_seconds"], error=run["error"],
        config=RunConfigDto.model_validate({k: config[k] for k in RunConfigDto.model_fields}),
        hard_rails=HardRailsDto(capital=capital, max_drawdown=float(config["max_drawdown"]),
                                costs="fees + slippage on",
                                square_off="off" if raw_sq is None else str(raw_sq)),
        versions=[VersionDto(version=v.version, rule_hash=v.rule_hash,
                             rule_set=RuleSetDto.model_validate(v.to_dict()))
                  for v in brain.ledger.versions(run_id)],
        equity=equity, holdout_used=run["holdout_used"],
        final_report=_final_report(brain, run_id, run), survivorship_note=SURVIVORSHIP_NOTE,
    )


@router.get("/runs/{run_id}/cycles", response_model=CyclesResponse)
def get_cycles(run_id: str, brain: _Brain | None = Depends(get_brain)) -> CyclesResponse:
    _run_or_404(brain, run_id)
    assert brain is not None  # a run was found
    by_cycle: dict[str, list[ProposalDto]] = {}
    for p in brain.ledger.proposals(run_id):
        by_cycle.setdefault(p["cycle_id"], []).append(ProposalDto.model_validate(
            {k: p[k] for k in ProposalDto.model_fields}))
    return CyclesResponse(cycles=[
        CycleDto(
            cycle_id=c["cycle_id"], index=c["index"],
            window=WindowDto(start=c["window"][0].isoformat(), end=c["window"][1].isoformat()),
            version=c["version"], scorecard=Scorecard.model_validate(c["scorecard"]),
            rows=[DiagnosticRowDto.model_validate(r) for r in c["diagnostics"]["rows"]],
            skipped_by_reason=c["diagnostics"]["skipped_by_reason"],
            equity_end=c["equity_end"], drawdown=c["drawdown"],
            proposals=by_cycle.get(c["cycle_id"], []),
        )
        for c in brain.ledger.cycles(run_id)
    ])


@router.get("/runs/{run_id}/tried", response_model=TriedResponse)
def get_tried(run_id: str, brain: _Brain | None = Depends(get_brain)) -> TriedResponse:
    _run_or_404(brain, run_id)
    assert brain is not None  # a run was found
    return TriedResponse(tried=[TriedDto.model_validate(t) for t in brain.ledger.tried(run_id)])


@router.get("/menu", response_model=MenuResponse)
def get_menu() -> MenuResponse:
    return MenuResponse(
        menu={name: MenuFieldDto(
            kind=spec.kind, choices=list(spec.choices),
            low=None if spec.low is None else float(spec.low),
            high=None if spec.high is None else float(spec.high),
            off_allowed=spec.off_allowed,
        ) for name, spec in MENU.items()},
        grids={s: {k: list(v) for k, v in grid.items()}
               for s, grid in STRATEGY_PARAM_GRIDS.items()},
    )


def _job_dto(job: Job) -> JobDto:
    return JobDto(job_id=job.job_id, kind=job.kind, run_id=job.run_id, state=job.state,
                  error=job.error, created_at=job.created_at, finished_at=job.finished_at)


@router.post("/jobs", response_model=JobAccepted, status_code=202)
def post_job(body: JobRequest, ledger: BrainLedger = Depends(get_writable_ledger)) -> JobAccepted:
    if body.run_id is not None and ledger.get_run(body.run_id) is None:
        raise HTTPException(status_code=404, detail="unknown run")
    try:
        return JobAccepted(job_id=ledger.enqueue(body.kind, body.run_id, body.payload))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/jobs/{job_id}", response_model=JobDto)
def get_job(job_id: str, brain: _Brain | None = Depends(get_brain)) -> JobDto:
    job = brain.ledger.get_job(job_id) if brain is not None else None
    if job is None:
        raise HTTPException(status_code=404, detail="unknown job")
    return _job_dto(job)


@router.get("/runs/{run_id}/jobs", response_model=JobsResponse)
def get_run_jobs(run_id: str, brain: _Brain | None = Depends(get_brain)) -> JobsResponse:
    _run_or_404(brain, run_id)
    assert brain is not None  # a run was found
    return JobsResponse(jobs=[_job_dto(j) for j in brain.ledger.jobs(run_id)])


# ``:path`` because a proposal id carries slashes (``<run>/c0/p1``).
@router.post("/proposals/{proposal_id:path}/discard", response_model=DiscardResponse)
def discard_proposal(
    proposal_id: str, brain: _Brain | None = Depends(get_brain)
) -> DiscardResponse:
    try:
        if brain is None:
            raise KeyError(proposal_id)
        brain.ledger.discard_proposal(proposal_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="unknown proposal") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return DiscardResponse(proposal_id=proposal_id, status="discarded")
