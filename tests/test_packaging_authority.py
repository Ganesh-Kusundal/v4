"""One package tree: no un-installable `tradex_shared` shim."""

from __future__ import annotations

import subprocess
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
# This file must state the banned name, so the scan below skips itself.
_SELF = Path(__file__).resolve()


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


def test_the_shared_tree_is_gone() -> None:
    assert not (_ROOT / "shared").exists(), (
        "shared/src was never a workspace member; it moved into tradex_domain"
    )


def test_nothing_imports_tradex_shared() -> None:
    """No Python source in this checkout imports the retired shim.

    Only tracked files are read: worktrees and scratch folders are not source
    this tree ships, and scanning them makes the test depend on what somebody
    else left on disk.
    """
    offenders: list[str] = []
    scanned = _tracked_python_files(_ROOT)
    assert _SELF in [p.resolve() for p in scanned], "the scan found no source files"
    for path in scanned:
        if {"__pycache__", ".venv", ".worktrees", ".git"} & set(path.parts):
            continue
        if path.resolve() == _SELF:
            continue
        if "tradex_shared" in path.read_text(encoding="utf-8", errors="ignore"):
            offenders.append(str(path.relative_to(_ROOT)))
    assert not offenders, f"tradex_shared still referenced by: {offenders}"


def test_tracked_file_scan_falls_back_without_git(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("x = 1\n")
    assert _tracked_python_files(tmp_path) == [tmp_path / "a.py"]
