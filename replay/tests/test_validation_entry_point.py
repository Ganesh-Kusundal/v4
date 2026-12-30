"""Who may construct a ``TradeValidationReport`` (AC-13).

Report generation was removed on 2026-12-26. Stored reports are still read back
and shown as a strategy's promotion status, so two properties still matter:
production code constructs a report only in ``rehydrate_report``, and nothing
under ``interfaces/src`` imports the report module.
"""

from __future__ import annotations

import ast
import io
import subprocess
import tokenize
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]


def _tracked_python_files(root: Path) -> list[Path]:
    """Git-tracked ``*.py`` under *root*; every ``*.py`` on disk without git."""
    if (root / ".git").exists():
        try:
            listed = subprocess.run(
                ["git", "ls-files", "-z", "*.py"],
                cwd=root, capture_output=True, text=True, check=True,
            ).stdout
        except (OSError, subprocess.CalledProcessError):
            pass
        else:
            # A tracked file deleted in the working tree is still listed.
            return [root / name for name in listed.split("\0") if (root / name).is_file()]
    return sorted(root.rglob("*.py"))


def _imported_modules(source: str) -> set[str]:
    modules: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            modules.add(node.module)
    return modules


def test_no_interface_module_imports_the_report_module():
    """A route is a presentation surface.

    If it could build the report, a crafted request could build a passing one,
    so the edge is refused structurally rather than by convention.
    """
    paths = [
        path for path in sorted((_ROOT / "interfaces/src").rglob("*.py"))
        if "__pycache__" not in path.parts
    ]
    assert paths, "the scan is looking at nothing"
    offenders = [
        str(path.relative_to(_ROOT))
        for path in paths
        if "tradex_analytics.validation_report"
        in _imported_modules(path.read_text(encoding="utf-8"))
    ]
    assert not offenders, offenders
    # Negative control: the scanner detects the import it forbids.
    assert "tradex_analytics.validation_report" in _imported_modules(
        "from tradex_analytics.validation_report import TradeValidationReport\n"
    )


def _constructs_a_report(source: str) -> bool:
    """Whether *source* calls ``TradeValidationReport(``, rather than naming it.

    An AST call, plus a text scan with the string and comment tokens removed. The
    tokenizing is the point: ``ValidationReportStore``'s ``rehydrate`` docstring
    carries the composition-root wiring verbatim, and a substring search calls
    that a second writer. It is not — the constructor there is the caller's, and
    it is a docstring. Stripping strings and comments rather than trusting the
    AST alone keeps the gate strong: a writer hidden behind an alias or a
    ``getattr`` is caught by the text half, which the AST half would miss.
    """
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if (getattr(func, "id", None) or getattr(func, "attr", None)) == (
            "TradeValidationReport"
        ):
            return True
    try:
        kept = [
            token.string
            for token in tokenize.generate_tokens(io.StringIO(source).readline)
            if token.type not in (tokenize.STRING, tokenize.COMMENT)
        ]
    except tokenize.TokenError:  # pragma: no cover - ast.parse already succeeded
        return False
    return "TradeValidationReport(" in "".join(kept)


def test_reports_are_constructed_only_for_rehydration():
    """Only stored-metric reconstruction may construct a report."""
    writers: list[str] = []
    for path in _tracked_python_files(_ROOT):
        parts = path.parts
        if any(
            p in {"node_modules", "__pycache__", ".git", "openalgo-charts", ".worktrees"}
            for p in parts
        ):
            continue
        if "tests" in parts or path.name.startswith("test_"):
            continue
        try:
            source = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):  # pragma: no cover - binary files
            continue
        if _constructs_a_report(source):
            writers.append(str(path.relative_to(_ROOT)))
    assert writers == [
        "analytics/src/tradex_analytics/validation_report.py",
    ], writers
    report_module = _ROOT / "analytics/src/tradex_analytics/validation_report.py"
    tree = ast.parse(report_module.read_text(encoding="utf-8"))
    rehydrator = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "rehydrate_report"
    )
    assert _constructs_a_report(ast.unparse(rehydrator))
    tree.body.remove(rehydrator)
    assert not _constructs_a_report(ast.unparse(tree))
    # Negative control: the search still finds a writer when there is one, so the
    # single-writer result above is the search working rather than the search
    # finding nothing anywhere.
    assert _constructs_a_report(
        "def build(kwargs):\n    return TradeValidationReport(**kwargs)\n"
    )
    # ...and does not fire on prose that merely shows the wiring.
    assert not _constructs_a_report(
        '"""Usage::\n\n    ValidationReportStore(p, rehydrate=lambda k:'
        " TradeValidationReport(**k))\n\"\"\"\n"
    )
