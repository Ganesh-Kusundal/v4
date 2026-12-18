import pytest

START = {
    "strategy_id": "sma_cross", "symbols": ["AAA"],
    "start": "2024-01-01", "end": "2026-12-17",
}


@pytest.mark.parametrize("kind, run_id, payload", [
    ("start_run", None, START),
    ("start_run", None, {**START, "min_round_trips": 0, "max_proposals": 0}),
    ("run_slice", "run1", {}),
    ("test_proposal", "run1", {"proposal_id": "proposal1"}),
    ("final_validate", "run1", {}),
])
def test_domain_accepts_brain_job_inputs(kind, run_id, payload):
    from tradex_domain.brain_jobs import validate_job_inputs

    assert validate_job_inputs(kind, run_id, payload) is None


@pytest.mark.parametrize("kind, run_id, payload, message", [
    ("unknown", "run1", {}, "job kind"),
    ("start_run", "run1", START, "takes no"),
    ("run_slice", None, {}, "needs a"),
    ("test_proposal", "run1", {}, "proposal_id"),
    ("run_slice", "run1", {"net_pnl": 9}, "net_pnl"),
    ("start_run", None, {}, "strategy_id"),
    ("start_run", None, {**START, "capital": 5}, "capital"),
    ("start_run", None, {**START, "max_drawdown": 0.99}, "max_drawdown"),
    ("start_run", None, {**START, "symbols": "AAA"}, "symbols"),
    ("start_run", None, {**START, "symbols": []}, "symbols"),
    ("start_run", None, {**START, "symbols": ["AAA", ""]}, "symbols"),
    ("start_run", None, {**START, "strategy_id": 7}, "strategy_id"),
    ("start_run", None, {**START, "start": "2024-13-01"}, "start"),
    ("start_run", None, {**START, "end": 20241231}, "end"),
    ("start_run", None, {**START, "train_days": True}, "train_days"),
    ("start_run", None, {**START, "slice_days": "95"}, "slice_days"),
    ("start_run", None, {**START, "holdout_days": 0}, "holdout_days"),
    ("start_run", None, {**START, "min_round_trips": -1}, "min_round_trips"),
    ("start_run", None, {**START, "max_proposals": -1}, "max_proposals"),
])
def test_domain_rejects_invalid_brain_job_inputs(kind, run_id, payload, message):
    from tradex_domain.brain_jobs import validate_job_inputs

    with pytest.raises(ValueError, match=message):
        validate_job_inputs(kind, run_id, payload)
