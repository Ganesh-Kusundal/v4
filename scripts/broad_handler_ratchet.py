#!/usr/bin/env python3
"""Ratchet broad exception handlers: fail if any package's count went UP.

A handler is broad when it is a bare ``except:`` or catches ``Exception`` /
``BaseException`` (bare name, ``builtins.`` attribute, or as a member of a
tuple). Counted per package, i.e. each ``<dir>/src/<pkg>`` directory, over
every git-tracked ``*.py`` file in it (every file on disk without git);
generated ``*_pb2.py`` / ``*_pb2_grpc.py`` are skipped. A file that does not
parse aborts the run (fail closed).

Usage:
    broad_handler_ratchet.py [--root DIR]                  print counts as JSON
    broad_handler_ratchet.py --check BASELINE [--root DIR] compare to baseline

BASELINE format (a file the caller owns; this script never writes it): a JSON
object mapping package key to allowed count, keys sorted, e.g.
    {"execution/src/tradex_execution": 12, "runtime/src/tradex_runtime": 3}
A package absent from the baseline is allowed 0. Exit 1 if any package exceeds
its baseline, or the baseline is missing/unparseable; counts below baseline pass
and are reported so the baseline can be lowered.
"""

from __future__ import annotations

import argparse
import ast
import json
import subprocess
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_BROAD = {"Exception", "BaseException"}


def _is_broad_name(node: ast.expr) -> bool:
    if isinstance(node, ast.Name):
        return node.id in _BROAD
    return isinstance(node, ast.Attribute) and node.attr in _BROAD


def _is_broad(h: ast.ExceptHandler) -> bool:
    t = h.type
    if t is None:
        return True
    if isinstance(t, ast.Tuple):
        return any(_is_broad_name(e) for e in t.elts)
    return _is_broad_name(t)


def _tracked_python_files(root: Path) -> set[Path] | None:
    """Git-tracked ``*.py`` under *root*, or None without git (count the disk)."""
    if not (root / ".git").exists():
        return None
    try:
        listed = subprocess.run(
            ["git", "ls-files", "-z", "*.py"],
            cwd=root, capture_output=True, text=True, check=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return None
    return {root / name for name in listed.split("\0") if name}


def count(root: Path) -> dict[str, int]:
    tracked = _tracked_python_files(root)
    out: dict[str, int] = {}
    for pkg in sorted(root.glob("**/src/*")):
        if not pkg.is_dir():
            continue
        parts = pkg.relative_to(root).parts
        # Skip venvs, node_modules, and nested worktrees: only the repo's own
        # top-level packages count (INT fix after ** glob swept them in).
        if any(
            p == ".venv" or p == "node_modules" or p == ".worktrees" or p.startswith(".")
            for p in parts
        ):
            continue
        files = sorted(pkg.rglob("*.py"))
        if tracked is not None:
            files = [f for f in files if f in tracked]
            if not files:  # a scratch or leftover folder, not a package of this repo
                continue
        n = 0
        for f in files:
            if f.name.endswith(("_pb2.py", "_pb2_grpc.py")):
                continue
            tree = ast.parse(f.read_text(encoding="utf-8"), filename=str(f))
            n += sum(isinstance(x, ast.ExceptHandler) and _is_broad(x) for x in ast.walk(tree))
        out[pkg.relative_to(root).as_posix()] = n
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--root", type=Path, default=_ROOT)
    ap.add_argument("--check", type=Path, metavar="BASELINE")
    args = ap.parse_args(argv)
    counts = count(args.root)
    if args.check is None:
        print(json.dumps(counts, indent=2, sort_keys=True))
        return 0
    try:
        base = json.loads(args.check.read_text())
        assert isinstance(base, dict) and all(isinstance(v, int) for v in base.values())
    except (OSError, ValueError, AssertionError) as exc:
        print(f"broad-handler ratchet: no usable baseline at {args.check}: {exc}", file=sys.stderr)
        return 1
    bad = {p: (n, base.get(p, 0)) for p, n in counts.items() if n > base.get(p, 0)}
    for p, (n, b) in sorted(bad.items()):
        print(f"broad-handler ratchet: {p}: {n} > baseline {b}", file=sys.stderr)
    lower = [p for p, n in counts.items() if n < base.get(p, 0)]
    if lower:
        print(f"broad-handler ratchet: below baseline, lower it: {', '.join(sorted(lower))}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
