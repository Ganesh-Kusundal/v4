"""mypy ratchet must fail closed on a missing/unparseable baseline (F12).

``main()`` used to call ``_BASELINE.read_text()`` unguarded: a fresh checkout
without the committed baseline crashed with FileNotFoundError instead of a
message, unlike ``ruff_ratchet.py`` which fails closed. Now: missing, empty
or unparseable baseline -> stderr message, exit 1.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_SCRIPT = _ROOT / "scripts" / "mypy_ratchet.py"

_spec = importlib.util.spec_from_file_location("mypy_ratchet", _SCRIPT)
assert _spec and _spec.loader
_ratchet = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_ratchet)


def _no_mypy(monkeypatch) -> None:
    monkeypatch.setattr(_ratchet, "_run_mypy", lambda: (0, "ok"))


def test_missing_baseline_fails_closed(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(_ratchet, "_BASELINE", tmp_path / "missing-baseline")
    _no_mypy(monkeypatch)
    assert _ratchet.main() == 1
    assert "no baseline" in capsys.readouterr().err.lower()


def test_unparseable_baseline_fails_closed(tmp_path: Path, monkeypatch, capsys) -> None:
    baseline = tmp_path / ".mypy_baseline"
    baseline.write_text("not-a-number\n", encoding="utf-8")
    monkeypatch.setattr(_ratchet, "_BASELINE", baseline)
    _no_mypy(monkeypatch)
    assert _ratchet.main() == 1
    assert "baseline" in capsys.readouterr().err.lower()
