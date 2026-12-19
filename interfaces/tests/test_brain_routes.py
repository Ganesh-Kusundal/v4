"""Read-only brain routes: each reads the ledger seeded in ``tmp_path`` and shapes JSON."""

from __future__ import annotations

import ast
import sqlite3
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tradex_analytics.validation_report import PROMOTION_CRITERIA, TradeValidationReport
from tradex_domain.rule_set import RuleSet
from tradex_execution.brain_ledger import BrainLedger
from tradex_execution.validation_report_store import ValidationReportStore
from tradex_interfaces.routes import brain as brain_routes
from tradex_interfaces.routes.brain import brain_db, get_brain, router

_FORBIDDEN = {"tradex_replay.brain", "tradex_replay.brain_final", "tradex_replay.brain_worker",
              "tradex_replay.validation"}
_SRC = Path(__file__).resolve().parents[1] / "src"
_CONFIG = {
    "symbols": ["RELIANCE"], "timeframe": "5m", "start": "2024-01-01", "end": "2026-12-17",
    "train_days": 365, "slice_days": 95, "holdout_days": 180, "capital": "1000000",
    "max_drawdown": "0.20", "min_round_trips": 30, "max_proposals": 2,
}
_CARD = {"net_pnl": -1200.5, "max_drawdown_pct": -3.2, "win_rate": 0.41, "expectancy": -8.1,
         "profit_factor": 0.8, "round_trips": 148, "fees": 5321.0}
_EMPTY_CARD = {**_CARD, "net_pnl": 0.0, "win_rate": None, "expectancy": None,
               "profit_factor": None, "round_trips": 0, "fees": 0.0}
_ROW = {"dimension": "trend", "bucket": "chop", "n": 40, "wins": 12, "net_pnl": -900.0,
        "avg_win": 110.0, "avg_loss": None, "fees": 1400.0, "worst_mae": 620.0}
_METRICS = {
    "strategy_id": "sma_cross", "parameter_set_hash": "h", "oos_sharpe": 1.5,
    "oos_round_trips": 120, "oos_fills": 240, "oos_span_days": 180.0, "expectancy": 3.0,
    "profit_factor": 1.4, "max_drawdown_pct": -5.0, "deflated_sharpe": 0.4,
    "param_stability_share_of_grid": 0.7, "net_pnl_at_2x_costs": 100.0, "bar_frequency": "5m",
}


def _epoch(day: str) -> int:  # 00:00 IST
    return int(datetime.fromisoformat(f"{day}T00:00:00+05:30").timestamp())


def _report(run_id: str, **changes: float) -> TradeValidationReport:
    """The real report for *run_id*'s holdout, with *changes* on the passing metrics."""
    return TradeValidationReport(report_id=f"{run_id}-holdout", **{**_METRICS, **changes})


class _ForgedReport:
    """A row the real class refuses to build: stored verdict says passed, metrics do not."""

    def __init__(self, report_id: str) -> None:
        self.report_id = report_id
        self.passed = self.survives_2x_costs = True
        self.failures: tuple[str, ...] = ()
        self.__dict__.update({**_METRICS, "oos_sharpe": -3.4})


def _seed(db: Path) -> dict[str, str]:
    """A finished run with one adopted and one rejected proposal, then a bare running run."""
    ledger = BrainLedger(db)
    seed = RuleSet(strategy_id="sma_cross", params={"fast": 5, "slow": 20})
    run = ledger.create_run(_CONFIG, seed)
    c0 = ledger.record_cycle(run, 0, (date(2025, 1, 1), date(2025, 4, 5)), 1, _CARD,
                             {"rows": [_ROW], "scorecard": _CARD,
                              "skipped_by_reason": {"vwap": 12}},
                             equity_end=998799.5, equity_peak=1000000.0, drawdown=0.012)
    adopted = ledger.record_proposal(c0, source="neighbour", prompt="SECRET", reply="SECRET",
                                     diagnosis="d", hypothesis="h", diff={"params.fast": 8},
                                     status="tested", reason="", rule_hash="hash-a")
    ledger.record_test(adopted, _CARD, 0.4, stress_scorecard=_CARD)
    ledger.set_proposal_status(adopted, "adopted", "better")
    ledger.adopt(run, RuleSet(strategy_id="sma_cross", params={"fast": 8, "slow": 20}, version=2),
                 adopted)
    ledger.record_proposal(c0, source="model", prompt="", reply="", diagnosis="d", hypothesis="h",
                           diff=None, status="invalid", reason="not on the menu")
    rejected = ledger.record_proposal(c0, source="neighbour", prompt="", reply="", diagnosis="d",
                                      hypothesis="h", diff={"side": "long"}, status="rejected",
                                      reason="net P&L not higher", rule_hash="hash-b")
    ledger.record_test(rejected, {**_CARD, "net_pnl": -2100.0}, -0.2, stress_scorecard=_CARD)
    ledger.record_cycle(run, 1, (date(2025, 4, 6), date(2025, 7, 9)), 2, _EMPTY_CARD,
                        {"rows": [], "scorecard": _EMPTY_CARD, "skipped_by_reason": {}},
                        equity_end=1001000.0, equity_peak=1001000.0, drawdown=0.0)
    ledger.set_state(run, "finished")
    other = ledger.create_run({**_CONFIG, "symbols": ["TCS"]}, seed)
    ledger.close()
    return {"run": run, "other": other}


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "brain.sqlite"


@pytest.fixture
def client(db: Path) -> TestClient:
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[brain_db] = lambda: db
    return TestClient(app)


def test_missing_ledger_is_an_empty_list_and_is_not_created(client: TestClient, db: Path) -> None:
    assert client.get("/api/brain/runs").json() == {"runs": []}
    assert not db.exists()


def test_unknown_run_is_404_on_every_run_route(client: TestClient, db: Path) -> None:
    _seed(db)
    for suffix in ("", "/cycles", "/tried"):
        reply = client.get(f"/api/brain/runs/nope{suffix}")
        assert (reply.status_code, reply.json()) == (404, {"detail": "unknown run"})


def test_in_the_full_app_the_404_is_the_app_error_envelope(db: Path) -> None:
    from tradex_interfaces.fastapi_app import create_app

    app = create_app(None)
    app.dependency_overrides[brain_db] = lambda: db
    reply = TestClient(app).get("/api/brain/runs/nope")
    assert reply.status_code == 404
    assert reply.json()["error"]["code"] == "not_found"
    assert reply.json()["error"]["message"] == "unknown run"


def test_runs_newest_first_with_epoch_seconds(client: TestClient, db: Path) -> None:
    ids = _seed(db)
    runs = client.get("/api/brain/runs").json()["runs"]
    assert [r["run_id"] for r in runs] == [ids["other"], ids["run"]]
    done = runs[1]
    assert {k: v for k, v in done.items() if k != "started_at"} == {
        "run_id": ids["run"], "strategy_id": "sma_cross", "state": "finished", "cycles": 2,
        "current_version": 2, "promotable": False, "error": None,
    }
    assert isinstance(done["started_at"], int)
    assert abs(done["started_at"] - datetime.now(UTC).timestamp()) < 60


def test_run_detail(client: TestClient, db: Path) -> None:
    run = _seed(db)["run"]
    body = client.get(f"/api/brain/runs/{run}").json()
    assert body["state"] == "finished" and body["strategy_id"] == "sma_cross"
    assert isinstance(body["started_at"], int) and isinstance(body["finished_at"], int)
    assert body["wall_seconds"] >= 0
    assert body["config"] == {
        "symbols": ["RELIANCE"], "timeframe": "5m", "start": "2024-01-01", "end": "2026-12-17",
        "train_days": 365, "slice_days": 95, "holdout_days": 180, "min_round_trips": 30,
        "max_proposals": 2,
    }
    assert body["hard_rails"] == {"capital": 1000000.0, "max_drawdown": 0.2,
                                  "costs": "fees + slippage on", "square_off": "15:00"}
    assert [v["version"] for v in body["versions"]] == [1, 2]
    assert body["versions"][1]["rule_set"] == RuleSet(
        strategy_id="sma_cross", params={"fast": 8, "slow": 20}, version=2).to_dict()
    assert body["versions"][0]["rule_hash"] != body["versions"][1]["rule_hash"]
    assert body["equity"] == [
        {"time": _epoch("2025-01-01"), "value": 1000000.0},
        {"time": _epoch("2025-04-05"), "value": 998799.5},
        {"time": _epoch("2025-07-09"), "value": 1001000.0},
    ]
    assert body["holdout_used"] is False and body["final_report"] is None
    assert body["survivorship_note"] == (
        "universe is today's index membership; earlier years are flattered")


def test_running_run_has_no_finish(client: TestClient, db: Path) -> None:
    other = _seed(db)["other"]
    body = client.get(f"/api/brain/runs/{other}").json()
    assert (body["state"], body["finished_at"], body["wall_seconds"]) == ("running", None, None)
    # No cycle yet: the first slice starts train_days after the run's start.
    assert body["equity"] == [{"time": _epoch("2024-12-31"), "value": 1000000.0}]


def test_final_report_and_promotable_follow_the_run_s_holdout_report(
    client: TestClient, db: Path
) -> None:
    ids = _seed(db)
    store = ValidationReportStore(db, rehydrate=lambda kw: kw)
    # Another run's passing report is that run's, and must not make this one promotable.
    store.save(_report(ids["other"]))
    store.save(_report(ids["run"], parameter_set_hash="h2", oos_sharpe=-3.4))
    store.close()
    report = client.get(f"/api/brain/runs/{ids['run']}").json()["final_report"]
    assert report["passed"] is False
    assert [c["name"] for c in report["criteria"]] == [
        "oos_sharpe", "oos_round_trips", "oos_span_days", "net_pnl_at_2x_costs",
        "deflated_sharpe", "param_stability_share_of_grid"]
    assert report["criteria"][0] == {"name": "oos_sharpe", "threshold": 1.0, "value": -3.4,
                                     "passed": False}
    runs = {r["run_id"]: r for r in client.get("/api/brain/runs").json()["runs"]}
    assert [runs[ids["run"]]["promotable"], runs[ids["other"]]["promotable"]] == [False, True]


def _cases() -> list[tuple[str, dict[str, float]]]:
    """Every criterion just failing, exactly at its threshold, and the all-pass report."""
    below = {"oos_sharpe": 0.99, "oos_round_trips": 99, "oos_span_days": 89.99,
             "net_pnl_at_2x_costs": -0.01, "deflated_sharpe": -0.01,
             "param_stability_share_of_grid": 0.59}
    cases: list[tuple[str, dict[str, float]]] = [("all-pass", {})]
    for c in PROMOTION_CRITERIA:
        cases.append((f"{c.field}-below", {c.field: below[c.field]}))
        # The strict criterion fails at its threshold; the inclusive ones pass there.
        cases.append((f"{c.field}-at-threshold", {c.field: c.threshold}))
    return cases


@pytest.mark.parametrize(("label", "changes"), _cases(), ids=[c[0] for c in _cases()])
def test_route_verdict_equals_the_real_validation_report(
    client: TestClient, db: Path, label: str, changes: dict[str, float]
) -> None:
    run = _seed(db)["run"]
    report = _report(run, **changes)
    store = ValidationReportStore(db, rehydrate=lambda kw: kw)
    store.save(report)
    store.close()
    body = client.get(f"/api/brain/runs/{run}").json()["final_report"]
    assert body["passed"] is report.passed
    assert body["criteria"] == [
        {"name": c.field, "threshold": c.threshold, "value": c.value_of(report),
         "passed": c.satisfied_by(report)}
        for c in report.criteria
    ]
    listed = {r["run_id"]: r for r in client.get("/api/brain/runs").json()["runs"]}
    assert listed[run]["promotable"] is report.passed


def test_the_bar_is_read_from_stored_metrics_not_the_stored_verdict_column(
    client: TestClient, db: Path
) -> None:
    run = _seed(db)["run"]
    store = ValidationReportStore(db, rehydrate=lambda kw: kw)
    store.save(_ForgedReport(f"{run}-holdout"))
    store.close()
    assert client.get(f"/api/brain/runs/{run}").json()["final_report"]["passed"] is False
    assert client.get("/api/brain/runs").json()["runs"][1]["promotable"] is False


def test_a_failing_second_open_still_closes_the_ledger(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(db)
    opened: list[BrainLedger] = []

    class _Spy(BrainLedger):
        def __init__(self, path: Path) -> None:
            super().__init__(path)
            opened.append(self)

    def boom(*_: object, **__: object) -> None:
        raise RuntimeError("store would not open")

    monkeypatch.setattr(brain_routes, "BrainLedger", _Spy)
    monkeypatch.setattr(brain_routes, "ValidationReportStore", boom)
    with pytest.raises(RuntimeError, match="store would not open"):
        next(get_brain(db))
    with pytest.raises(Exception, match="closed"):  # sqlite3.ProgrammingError
        opened[0].list_runs()


def test_cycles(client: TestClient, db: Path) -> None:
    run = _seed(db)["run"]
    cycles = client.get(f"/api/brain/runs/{run}/cycles").json()["cycles"]
    first, second = cycles
    assert (first["cycle_id"], first["index"], first["version"]) == (f"{run}/c0", 0, 1)
    assert first["window"] == {"start": "2025-01-01", "end": "2025-04-05"}
    assert first["scorecard"] == _CARD and first["rows"] == [_ROW]
    assert first["skipped_by_reason"] == {"vwap": 12}
    assert (first["equity_end"], first["drawdown"]) == (998799.5, 0.012)
    adopted, invalid, rejected = first["proposals"]
    assert adopted == {
        "proposal_id": f"{run}/c0/p0", "source": "neighbour", "diagnosis": "d",
        "hypothesis": "h", "diff": {"params.fast": 8}, "status": "adopted", "reason": "better",
        "trial": {"scorecard": _CARD, "stress_scorecard": _CARD, "sharpe": 0.4},
    }
    assert (invalid["diff"], invalid["trial"], invalid["status"]) == (None, None, "invalid")
    assert rejected["trial"]["scorecard"]["net_pnl"] == -2100.0
    assert "SECRET" not in client.get(f"/api/brain/runs/{run}/cycles").text
    assert second["scorecard"]["win_rate"] is None and second["proposals"] == []


def test_tried(client: TestClient, db: Path) -> None:
    run = _seed(db)["run"]
    tried = client.get(f"/api/brain/runs/{run}/tried").json()["tried"]
    seed = RuleSet(strategy_id="sma_cross", params={"fast": 5, "slow": 20})
    assert tried[0] == {"cycle": None, "rule_hash": seed.rule_hash, "diff": None,
                        "status": "seed", "reason": "", "net_pnl": None}
    assert tried[-1] == {"cycle": 0, "rule_hash": "hash-b", "diff": {"side": "long"},
                         "status": "rejected", "reason": "net P&L not higher", "net_pnl": -2100.0}
    assert len(tried) == 3  # the invalid proposal produced no rule set


def test_menu(client: TestClient) -> None:
    body = client.get("/api/brain/menu").json()
    assert body["menu"]["side"] == {"kind": "choice", "choices": ["both", "long", "short"],
                                    "low": None, "high": None, "off_allowed": False}
    assert body["menu"]["gap_max_pct"] == {"kind": "number", "choices": [], "low": 0.5,
                                           "high": 5.0, "off_allowed": True}
    assert body["menu"]["params"]["kind"] == "params"
    assert body["grids"]["sma_cross"] == {"fast": [3, 5, 8, 13], "slow": [20, 30, 50]}


def test_no_interfaces_file_imports_the_brain_loop() -> None:
    """The loop writes the ledger and the report; a route may read, never run it."""
    offenders = []
    for path in sorted(_SRC.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module, *(f"{node.module}.{a.name}" for a in node.names)]
            else:
                continue
            offenders += [f"{path.name}: {n}" for n in names
                          if n in _FORBIDDEN]
    assert offenders == []


# ---------------------------------------------------------------- job routes


def _post(client: TestClient, body: dict) -> object:
    return client.post("/api/brain/jobs", json=body)


def test_a_valid_job_is_accepted_and_pending(client: TestClient, db: Path) -> None:
    run = _seed(db)["run"]
    reply = _post(client, {"kind": "run_slice", "run_id": run})
    assert reply.status_code == 202
    job = client.get(f"/api/brain/jobs/{reply.json()['job_id']}").json()
    assert job["kind"] == "run_slice" and job["run_id"] == run and job["state"] == "pending"
    assert (job["error"], job["finished_at"]) == (None, None)
    assert isinstance(job["created_at"], str)


def test_a_start_run_job_may_create_the_ledger_file(client: TestClient, db: Path) -> None:
    reply = _post(client, {"kind": "start_run", "run_id": None, "payload": {
        "strategy_id": "sma_cross", "symbols": ["AAA"], "start": "2024-01-01",
        "end": "2026-12-17"}})
    assert reply.status_code == 202 and db.exists()
    assert client.get(f"/api/brain/jobs/{reply.json()['job_id']}").json()["run_id"] is None


@pytest.mark.parametrize("body", [
    {"kind": "nope", "run_id": None},
    {"kind": "run_slice", "run_id": "RUN", "payload": {"sharpe": 1}},
    {"kind": "test_proposal", "run_id": "RUN"},
    {"kind": "run_slice", "run_id": None},
    {"kind": "start_run", "run_id": "RUN", "payload": {"strategy_id": "sma_cross"}},
    {"kind": "start_run", "run_id": None, "payload": {
        "strategy_id": "sma_cross", "symbols": ["AAA"], "start": "2024-01-01",
        "end": "2026-12-17", "capital": "5", "max_drawdown": "0.99"}},
    {"kind": "start_run", "run_id": None, "payload": {
        "strategy_id": "sma_cross", "symbols": 5, "start": "2024-01-01", "end": "2026-12-17"}},
])
def test_a_job_the_ledger_refuses_is_422(client: TestClient, db: Path, body: dict) -> None:
    run = _seed(db)["run"]
    body = {**body, "run_id": run if body["run_id"] == "RUN" else body["run_id"]}
    assert _post(client, body).status_code == 422
    ledger = BrainLedger(db)
    try:
        assert ledger.jobs(run) == []
    finally:
        ledger.close()


def test_a_job_for_an_unknown_run_is_404_and_a_bad_body_is_422(
    client: TestClient, db: Path
) -> None:
    _seed(db)
    assert _post(client, {"kind": "run_slice", "run_id": "nope"}).status_code == 404
    assert _post(client, {"kind": "run_slice", "run_id": "x", "extra": 1}).status_code == 422
    assert _post(client, {"kind": "run_slice", "run_id": "x", "payload": [1]}).status_code == 422


def test_unknown_job_is_404(client: TestClient, db: Path) -> None:
    assert client.get("/api/brain/jobs/job9").status_code == 404  # no ledger at all
    _seed(db)
    assert client.get("/api/brain/jobs/job9").status_code == 404


def test_a_run_s_jobs_come_in_queue_order(client: TestClient, db: Path) -> None:
    ids = _seed(db)
    run = ids["run"]
    first = _post(client, {"kind": "run_slice", "run_id": run}).json()["job_id"]
    other = _post(client, {"kind": "run_slice", "run_id": ids["other"]}).json()["job_id"]
    second = _post(client, {"kind": "final_validate", "run_id": run}).json()["job_id"]
    jobs = client.get(f"/api/brain/runs/{run}/jobs").json()["jobs"]
    assert [j["job_id"] for j in jobs] == [first, second] and other not in {first, second}
    assert client.get("/api/brain/runs/nope/jobs").status_code == 404


def _counts(db: Path) -> dict[str, int]:
    conn = sqlite3.connect(db)
    try:
        return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]  # noqa: S608
                for t in ("brain_cycle", "brain_trial", "brain_proposal", "brain_version")}
    finally:
        conn.close()


def _proposed(db: Path, run: str) -> str:
    ledger = BrainLedger(db)
    pid = ledger.record_proposal(f"{run}/c1", source="neighbour", prompt="", reply="",
                                 diagnosis="d", hypothesis="h", diff={"params.fast": 3},
                                 status="proposed", reason="", rule_hash="hash-c")
    ledger.close()
    return pid


def test_discard_a_proposed_proposal(client: TestClient, db: Path) -> None:
    run = _seed(db)["run"]
    pid = _proposed(db, run)
    before = _counts(db)
    reply = client.post(f"/api/brain/proposals/{pid}/discard")  # the id holds slashes
    assert (reply.status_code, reply.json()) == (200, {"proposal_id": pid, "status": "discarded"})
    assert _counts(db) == before
    shown = {p["proposal_id"]: p["status"] for c in
             client.get(f"/api/brain/runs/{run}/cycles").json()["cycles"] for p in c["proposals"]}
    assert shown[pid] == "discarded"
    assert client.post(f"/api/brain/proposals/{pid}/discard").status_code == 409


def test_discard_refuses_a_decided_proposal_and_404s_an_unknown_one(
    client: TestClient, db: Path
) -> None:
    run = _seed(db)["run"]
    adopted = f"{run}/c0/p0"
    assert client.post(f"/api/brain/proposals/{adopted}/discard").status_code == 409
    assert client.post("/api/brain/proposals/nope/discard").status_code == 404


def test_a_failed_run_shows_its_error_in_both_run_dtos(client: TestClient, db: Path) -> None:
    ids = _seed(db)
    ledger = BrainLedger(db)
    ledger.set_state(ids["other"], "failed", error="RuntimeError: no bars")
    ledger.close()
    detail = client.get(f"/api/brain/runs/{ids['other']}").json()
    listed = {r["run_id"]: r for r in client.get("/api/brain/runs").json()["runs"]}
    assert (detail["state"], detail["error"]) == ("failed", "RuntimeError: no bars")
    assert listed[ids["other"]]["error"] == "RuntimeError: no bars"
    assert listed[ids["run"]]["error"] is None


def test_get_run_renders_none_square_off_as_off(client: TestClient, db: Path) -> None:
    ledger = BrainLedger(db)
    seed = RuleSet(strategy_id="sma_cross", params={"fast": 5, "slow": 20})
    run_id = ledger.create_run({**_CONFIG, "timeframe": "1d", "square_off": None}, seed)
    ledger.close()
    body = client.get(f"/api/brain/runs/{run_id}").json()
    assert body["hard_rails"]["square_off"] == "off"
