"""broad_handler_ratchet: exact counts on a synthetic tree, and the check gate."""

from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parent.parent / "broad_handler_ratchet.py"
_spec = importlib.util.spec_from_file_location("broad_handler_ratchet", _SCRIPT)
assert _spec and _spec.loader
r = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(r)

_A = """
try: pass
except: pass                       # bare
try: pass
except Exception: pass             # broad
try: pass
except BaseException as e: pass    # broad
try: pass
except (ValueError, Exception): pass   # broad via tuple
try: pass
except builtins.Exception: pass    # broad via attribute
try: pass
except ValueError: pass            # narrow
try: pass
except (KeyError, OSError): pass   # narrow
"""


def _tree(tmp: Path) -> Path:
    (tmp / "alpha/src/pkg_a").mkdir(parents=True)
    (tmp / "alpha/src/pkg_a/m.py").write_text(_A)
    (tmp / "beta/src/pkg_b").mkdir(parents=True)
    (tmp / "beta/src/pkg_b/m.py").write_text("try: pass\nexcept Exception: pass\n")
    (tmp / "beta/src/pkg_b/x_pb2.py").write_text("try: pass\nexcept Exception: pass\n")  # generated
    (tmp / "beta/tests").mkdir()
    (tmp / "beta/tests/t.py").write_text("try: pass\nexcept Exception: pass\n")  # not under src
    (tmp / "services/duckdb-analytics/src/duck_analytics").mkdir(parents=True)
    (tmp / "services/duckdb-analytics/src/duck_analytics/m.py").write_text(
        "try: pass\nexcept Exception: pass\n"
    )  # nested src/** must be counted
    (tmp / ".venv/lib/src/junk").mkdir(parents=True)
    (tmp / ".venv/lib/src/junk/m.py").write_text(_A)  # venv must not be swept in by **
    return tmp


def _baseline(tmp: Path, data: dict) -> Path:
    p = tmp / "baseline.json"
    p.write_text(json.dumps(data))
    return p


def test_counts_synthetic_tree_exactly(tmp_path: Path) -> None:
    assert r.count(_tree(tmp_path)) == {
        "alpha/src/pkg_a": 5, "beta/src/pkg_b": 1,
        "services/duckdb-analytics/src/duck_analytics": 1,
    }


def test_passes_at_baseline(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    b = _baseline(
        tmp_path,
        {"alpha/src/pkg_a": 5, "beta/src/pkg_b": 1,
         "services/duckdb-analytics/src/duck_analytics": 1},
    )
    assert r.main(["--root", str(root), "--check", str(b)]) == 0


def test_passes_below_baseline(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    b = _baseline(
        tmp_path,
        {"alpha/src/pkg_a": 9, "beta/src/pkg_b": 1,
         "services/duckdb-analytics/src/duck_analytics": 1},
    )
    assert r.main(["--root", str(root), "--check", str(b)]) == 0


def test_fails_on_injected_handler(tmp_path: Path, capsys) -> None:
    root = _tree(tmp_path)
    b = _baseline(
        tmp_path,
        {"alpha/src/pkg_a": 5, "beta/src/pkg_b": 1,
         "services/duckdb-analytics/src/duck_analytics": 1},
    )
    (root / "beta/src/pkg_b/new.py").write_text("try: pass\nexcept Exception: pass\n")
    assert r.main(["--root", str(root), "--check", str(b)]) == 1
    assert "beta/src/pkg_b" in capsys.readouterr().err


def test_package_missing_from_baseline_counts_as_zero(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    b = _baseline(tmp_path, {"alpha/src/pkg_a": 5})
    assert r.main(["--root", str(root), "--check", str(b)]) == 1


def test_missing_baseline_fails_closed(tmp_path: Path) -> None:
    assert r.main(["--root", str(_tree(tmp_path)), "--check", str(tmp_path / "nope")]) == 1


def test_output_is_deterministic(tmp_path: Path, capsys) -> None:
    root = _tree(tmp_path)
    r.main(["--root", str(root)])
    first = capsys.readouterr().out
    r.main(["--root", str(root)])
    assert capsys.readouterr().out == first
    assert json.loads(first) == {
        "alpha/src/pkg_a": 5, "beta/src/pkg_b": 1,
        "services/duckdb-analytics/src/duck_analytics": 1,
    }


def test_only_tracked_files_count_in_a_git_repo(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    src = "try: pass\nexcept Exception: pass\n"
    for name in ("alpha/src/pkg_a/tracked.py", "alpha/src/pkg_a/untracked.py",
                 "scratch/src/pkg_b/untracked.py"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(src)
    subprocess.run(["git", "add", "alpha/src/pkg_a/tracked.py"], cwd=tmp_path, check=True)
    assert r.count(tmp_path) == {"alpha/src/pkg_a": 1}
