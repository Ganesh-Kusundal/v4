"""One brain job, run with the loop's own step functions (spec 8.4, manual mode).

A job carries only its inputs; the run it names stores everything else (config,
seed, proposer name), so a job runs the same step :func:`~tradex_replay.brain.run_brain`
would, and a manual run leaves the same ledger records as an automatic one.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import fields
from datetime import date
from decimal import Decimal
from typing import Any

from tradex_application.backtest_runs import STRATEGY_DEFAULTS
from tradex_domain.rule_set import RuleSet
from tradex_execution.brain_ledger import BrainLedger, Job
from tradex_execution.validation_report_store import ValidationReportStore

from tradex_replay.brain import (
    BrainConfig,
    LoadBars,
    Proposer,
    RunFn,
    run_slice,
    start_run,
    test_proposal,
)
from tradex_replay.brain_final import final_validation

_PARSE: Mapping[str, Callable[[Any], Any]] = {
    "symbols": tuple, "start": date.fromisoformat, "end": date.fromisoformat,
    "capital": Decimal, "max_drawdown": Decimal,
}


def config_from_dict(data: Mapping[str, Any]) -> BrainConfig:
    """A ``BrainConfig`` from its stored (JSON) form; an unknown key raises ``ValueError``."""
    unknown = set(data) - {f.name for f in fields(BrainConfig)}
    if unknown:
        raise ValueError(f"unknown config field(s): {sorted(unknown)}")
    symbols = data.get("symbols")
    if not isinstance(symbols, list) or not symbols or not all(isinstance(x, str) and x
                                                               for x in symbols):
        raise ValueError(f"symbols must be a non-empty list of names, got {symbols!r}")
    return BrainConfig(**{k: _PARSE.get(k, lambda v: v)(v) for k, v in data.items()})


def run_job(
    ledger: BrainLedger,
    job: Job,
    *,
    load_bars: LoadBars,
    runs_for: Callable[[BrainConfig], tuple[RunFn, RunFn]],
    proposer_for: Callable[[str], Proposer],
    store: ValidationReportStore,
) -> str | None:
    """Run a claimed *job* and finish it; returns the error text, or ``None``.

    ``runs_for(config)`` gives ``(run_fn, stress_run_fn)`` for the run's capital;
    ``proposer_for(name)`` the proposer a run was started with. A ``run_slice``
    that fails after writing its slice leaves the run half-written, so the run
    is ``failed`` too; a step that fails before writing anything can be retried.
    """
    cycles = len(ledger.cycles(job.run_id)) if job.run_id else 0
    created = None
    try:
        if job.kind == "start_run":
            payload = dict(job.payload)
            strategy_id, proposer = payload.pop("strategy_id"), payload.pop("proposer", "neighbour")
            proposer_for(proposer)  # an unknown proposer fails before a run exists
            seed = RuleSet(strategy_id=strategy_id, params=dict(STRATEGY_DEFAULTS[strategy_id]))
            created = start_run(ledger, config_from_dict(payload), seed, proposer=proposer)
        else:
            run = ledger.get_run(job.run_id or "")
            if run is None:
                raise KeyError(f"no run {job.run_id}")
            stored = dict(run["config"])
            name = stored.pop("proposer", None)
            if name is None:
                raise ValueError(f"run {job.run_id} stores no proposer (it predates jobs); "
                                 "it cannot be resumed here")
            config = config_from_dict(stored)
            run_fn, stress_fn = runs_for(config)
            if job.kind == "run_slice":
                run_slice(ledger, run["run_id"], config=config, load_bars=load_bars,
                          run_fn=run_fn, proposer=proposer_for(name))
            elif job.kind == "test_proposal":
                test_proposal(ledger, run["run_id"], job.payload["proposal_id"], config=config,
                              load_bars=load_bars, run_fn=run_fn, stress_run_fn=stress_fn)
            else:
                final_validation(ledger, run["run_id"], config=config, load_bars=load_bars,
                                 run_fn=run_fn, stress_run_fn=stress_fn, store=store)
    except Exception as exc:  # a failed job is recorded, never fatal to the worker
        error = f"{type(exc).__name__}: {exc}"
        if job.kind == "run_slice" and job.run_id and len(ledger.cycles(job.run_id)) > cycles:
            ledger.set_state(job.run_id, "failed", error=error)
        ledger.finish(job.job_id, error=error)
        return error
    ledger.finish(job.job_id, error=None, run_id=created)
    return None


def recover_interrupted(ledger: BrainLedger) -> list[str]:
    """For a worker starting up (it holds the ledger's worker lock, so nothing else is
    mid-job): fail every job left ``running``; an interrupted ``run_slice`` may have
    written its slice and not its proposals, so its run is ``failed`` too."""
    error = "interrupted: worker restarted"
    failed = ledger.fail_running(error)
    for job_id in failed:
        job = ledger.get_job(job_id)
        run = ledger.get_run(job.run_id) if job and job.run_id else None
        if job and job.kind == "run_slice" and run and run["state"] == "running":
            ledger.set_state(run["run_id"], "failed", error=f"{error} during a slice")
    return failed
