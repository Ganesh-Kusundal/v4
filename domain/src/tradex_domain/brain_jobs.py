"""Brain job input contract, independent of queue persistence."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import Any

# Browser jobs cannot override the owner's capital or drawdown rails.
JOB_INPUTS: Mapping[str, frozenset[str]] = {
    "start_run": frozenset({
        "strategy_id", "proposer", "symbols", "start", "end", "timeframe", "train_days",
        "slice_days", "holdout_days", "min_round_trips", "max_proposals",
    }),
    "run_slice": frozenset(),
    "test_proposal": frozenset({"proposal_id"}),
    "final_validate": frozenset(),
}
_START_RUN_NEEDS = frozenset({"strategy_id", "symbols", "start", "end"})


def validate_job_inputs(kind: str, run_id: str | None, payload: Mapping[str, Any]) -> None:
    if kind not in JOB_INPUTS:
        raise ValueError(f"job kind {kind!r} is not one of {sorted(JOB_INPUTS)}")
    if (run_id is None) != (kind == "start_run"):
        raise ValueError(f"{kind}: {'takes no' if kind == 'start_run' else 'needs a'} run_id")
    wanted, keys = JOB_INPUTS[kind], set(payload)
    required = _START_RUN_NEEDS if kind == "start_run" else wanted
    if not required <= keys <= wanted:
        raise ValueError(f"{kind}: payload keys {sorted(keys)}; it needs {sorted(required)} "
                         f"and takes only {sorted(wanted)}")
    if kind == "start_run":
        _check_start_run(payload)


def _check_start_run(payload: Mapping[str, Any]) -> None:
    symbols = payload["symbols"]
    if not isinstance(symbols, list) or not symbols or not all(
        isinstance(x, str) and x for x in symbols
    ):
        raise ValueError(f"start_run: symbols must be a non-empty list of names, got {symbols!r}")
    strategy_id = payload["strategy_id"]
    if not isinstance(strategy_id, str) or not strategy_id:
        raise ValueError(f"start_run: strategy_id must be a name, got {strategy_id!r}")
    for key in ("start", "end"):
        try:
            date.fromisoformat(payload[key])
        except (TypeError, ValueError):
            raise ValueError(
                f"start_run: {key} must be an ISO date, got {payload[key]!r}") from None
    for key in ("train_days", "slice_days", "holdout_days", "min_round_trips", "max_proposals"):
        value = payload.get(key, 1)
        if type(value) is not int or value < (1 if key.endswith("_days") else 0):
            raise ValueError(f"start_run: {key} must be a whole number, got {value!r}")
