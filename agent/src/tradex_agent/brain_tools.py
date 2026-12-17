"""The brain's MCP tools: read ledger runs, save/list/read/validate rule-set files.

Nothing here places an order. The only writes are one new file under the rule-set
folder (``rule_set_save``) and one report row in the brain store (``rule_set_validate``).
"""

from __future__ import annotations

import json
from datetime import date
from typing import Any

from tradex_analytics.validation_report import rehydrate_report
from tradex_application.rule_set_files import (
    RuleSetFile,
    brain_store_path,
    list_rule_set_files,
    load_rule_set_file,
    parse_rule_set_file,
    save_rule_set_file,
)
from tradex_execution.brain_ledger import BrainLedger
from tradex_execution.validation_report_store import ValidationReportStore

from tradex_agent.brain_validate import NoVerdict, validate_rules

# The `tradex-brain validate` parser's defaults (a test pins them to it).
TRAIN_DAYS = 250
TEST_DAYS = 65


def _plain(value: Any) -> Any:
    """JSON-safe copy: Decimals and dates as the strings the ledger renders them as."""
    return json.loads(json.dumps(value, default=str))


def brain_list_runs() -> dict[str, Any]:
    path = brain_store_path()
    if not path.exists():  # BrainLedger would create it
        return {"runs": []}
    ledger = BrainLedger(path)
    try:
        return {"runs": _plain(ledger.list_runs())}
    finally:
        ledger.close()


def brain_get_run(run_id: str) -> dict[str, Any]:
    path = brain_store_path()
    ledger = BrainLedger(path) if path.exists() else None
    try:
        run = ledger.get_run(run_id) if ledger else None
        if ledger is None or run is None:
            raise ValueError(f"unknown run: {run_id!r}")
        return _plain({
            "run": run,
            "versions": [v.to_dict() for v in ledger.versions(run_id)],
            "cycles": ledger.cycles(run_id),
            "proposals": ledger.proposals(run_id),
            "tried": ledger.tried(run_id),
        })
    finally:
        if ledger:
            ledger.close()


def _statuses(identities: list[str]) -> dict[str, str]:
    path = brain_store_path()
    if not path.exists():  # the store would create it
        return {i: "not_evaluated" for i in identities}
    store = ValidationReportStore(path, rehydrate=rehydrate_report)
    try:
        return {i: store.promotion_status(i) for i in identities}
    finally:
        store.close()


def rule_set_save(
    name: str,
    rule_set: dict[str, Any],
    symbols: list[str],
    timeframe: str,
    note: str = "",
    source: dict[str, Any] | None = None,
) -> dict[str, Any]:
    file = parse_rule_set_file({
        "name": name, "rule_set": rule_set, "symbols": symbols, "timeframe": timeframe,
        "note": note, "source": source,
    })
    path = save_rule_set_file(file)
    return {"identity": file.identity, "path": str(path)}


def rule_set_list() -> dict[str, Any]:
    files = list_rule_set_files()
    status = _statuses([f.identity for f in files])
    return {"rule_sets": [
        {"name": f.name, "identity": f.identity, "strategy_id": f.rule_set.strategy_id,
         "symbols": list(f.symbols), "timeframe": f.timeframe, "validation": status[f.identity]}
        for f in files
    ]}


def rule_set_get(name: str) -> dict[str, Any]:
    file = load_rule_set_file(name)
    return _plain({**file.to_dict(), "identity": file.identity,
                   "validation": _statuses([file.identity])[file.identity]})


def rule_set_validate(name: str, start: str, end: str) -> dict[str, Any]:
    file: RuleSetFile = load_rule_set_file(name)
    identity = file.identity
    try:
        report = validate_rules(
            file.rule_set, file.symbols, file.timeframe,
            date.fromisoformat(start), date.fromisoformat(end),
            report_strategy_id=identity, db=brain_store_path(),
            train_days=TRAIN_DAYS, test_days=TEST_DAYS, frozen=True,
        )
    except NoVerdict as exc:
        return {"identity": identity, "passed": False, "no_verdict": str(exc)}
    return {
        "identity": identity,
        "passed": report.passed,
        "report_id": report.report_id,
        "criteria": [
            {"criterion": c.describe(), "value": c.value_of(report),
             "passed": c.satisfied_by(report)}
            for c in report.criteria
        ],
        "failures": list(report.failures),
    }
