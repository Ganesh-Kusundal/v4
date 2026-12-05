"""Coverage floors must fail closed (F7).

Two reproduced defects: (1) the CI pytest step ran without ``--cov-branch``,
so the JSON had no ``missing_branches`` key and ``_measure`` crashed with
KeyError; (2) ``evaluate()`` treated an absent package/member as covered
(``_pct(0, 0) == 100``) and omitted duckdb/gateway rows entirely when missing,
so a package dropping out of the report passed vacuously. The fix: CI runs
``--cov-branch``, ``evaluate()`` raises ValueError naming any expected
member/package missing from the report (and any report without branch keys),
and ``_pct(0, 0)`` is 0.0 -- absence can never read as 100%.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent
_SCRIPT = _ROOT / "scripts" / "coverage_floors.py"

_spec = importlib.util.spec_from_file_location("coverage_floors", _SCRIPT)
assert _spec and _spec.loader
_floors = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_floors)


def _branch_entry(covered: int = 90, missing: int = 10) -> dict:
    return {
        "summary": {
            "covered_lines": covered,
            "missing_lines": 100 - covered,
            "covered_branches": covered,
            "missing_branches": missing,
        }
    }


def _complete_report() -> dict:
    files: dict[str, dict] = {}
    members = {m for ms in _floors._MEMBERS.values() for m in ms}
    members.add("tradex_gateway")
    for member in sorted(members):
        files[f"x/src/{member}/mod.py"] = _branch_entry()
    files["services/duckdb-analytics/src/duck_analytics/mod.py"] = _branch_entry()
    return {"files": files}


def test_complete_branch_report_evaluates_all_rows() -> None:
    rows = _floors.evaluate(_complete_report())
    names = {name for name, _, _ in rows}
    assert names == set(_floors._MEMBERS) | {"duckdb_analytics", "tradex_gateway"}
    assert all(pct >= floor for _, pct, floor in rows)


def test_missing_member_fails_instead_of_vacuous_pass() -> None:
    report = _complete_report()
    del report["files"]["x/src/tradex_reactive/mod.py"]
    with pytest.raises(ValueError, match="tradex_reactive"):
        _floors.evaluate(report)


def test_missing_duckdb_fails_instead_of_omitted_row() -> None:
    report = _complete_report()
    del report["files"]["services/duckdb-analytics/src/duck_analytics/mod.py"]
    with pytest.raises(ValueError, match="duckdb"):
        _floors.evaluate(report)


def test_missing_gateway_fails_instead_of_omitted_row() -> None:
    report = _complete_report()
    del report["files"]["x/src/tradex_gateway/mod.py"]
    with pytest.raises(ValueError, match="tradex_gateway"):
        _floors.evaluate(report)


def test_line_mode_report_fails_closed_not_keyerror() -> None:
    report = _complete_report()
    for entry in report["files"].values():
        entry["summary"].pop("missing_branches")
        entry["summary"].pop("covered_branches")
    with pytest.raises(ValueError, match="branch"):
        _floors.evaluate(report)


def test_pct_of_nothing_is_zero_not_hundred() -> None:
    assert _floors._pct(0, 0) == 0.0


def test_cli_missing_package_exits_1_without_traceback(tmp_path: Path) -> None:
    report = _complete_report()
    del report["files"]["x/src/tradex_reactive/mod.py"]
    target = tmp_path / "coverage.json"
    target.write_text(json.dumps(report), encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(_SCRIPT), "--json", str(target)],
        capture_output=True,
        text=True,
        cwd=_ROOT,
    )
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "tradex_reactive" in proc.stdout + proc.stderr
    assert "Traceback" not in proc.stderr
    assert "KeyError" not in proc.stderr
