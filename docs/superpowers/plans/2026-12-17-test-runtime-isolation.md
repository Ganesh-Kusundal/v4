# Test Runtime Isolation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the broader pytest suite pass while an independent TradeX server keeps writing `runtime/paper/paper.sqlite-wal`.

**Architecture:** A pytest-owned `RuntimeWriteGuard` installed in `pytest_configure` uses Python's process-local audit hook to reject and record mutating operations aimed at `<repo>/runtime`. A server in another process never invokes this hook, so its legitimate database writes cannot fail the suite. The existing global before/after directory snapshot is removed because it cannot distinguish the server's writes from pytest's writes.

**Tech Stack:** Python 3.12+, pytest hooks, `sys.addaudithook`, `pathlib`, `sqlite3`.

**Spec:** This plan implements the approved diagnosis from the test-isolation discussion. No separate design document exists.

## Global Constraints

- Do not stop, restart, signal, or modify the running server (last observed PID 60562).
- Never write test fixtures into the real `<repo>/runtime`; all guard tests use `tmp_path`.
- Keep `TRADEX_RUNTIME_DIR` pinned in `pytest_configure` before collection.
- Preserve the `__pycache__`/`.pyc` exemption so import bytecode writes do not fail tests.
- A blocked write must fail the calling test immediately and still make `pytest_sessionfinish` fail if the test catches `PermissionError`.
- Remove the global directory snapshot; do not keep it as a fallback because unrelated process writes cause false positives.
- No commits unless the user explicitly requests one. Leave all existing unrelated working-tree changes untouched.

---

### Task 1: Add the process-local runtime write guard

**Files:**
- Modify: `conftest.py`
- Test: `tests/test_hermetic_runtime.py`

**Interfaces:**
- Consumes: `_root_conftest(config)` test helper already in `tests/test_hermetic_runtime.py`.
- Produces:
  - `RuntimeWriteGuard(root: Path | str)`
  - `RuntimeWriteGuard.install() -> None`
  - `RuntimeWriteGuard.close() -> None`
  - `RuntimeWriteGuard.violations -> tuple[str, ...]`
  - `RuntimeWriteGuard.root -> Path`
  - `RuntimeWriteGuard.active -> bool`

- [ ] **Step 1: Add failing guard tests**

Append these imports and tests to `tests/test_hermetic_runtime.py` (add `subprocess`, `sqlite3`, and `sys` to the existing stdlib imports):

```python
import sqlite3
import subprocess
import sys
```

```python
def test_guard_blocks_a_protected_write_and_records_it(tmp_path: Path, pytestconfig) -> None:
    root_conftest = _root_conftest(pytestconfig)
    protected = tmp_path / "runtime"
    protected.mkdir()
    guard = root_conftest.RuntimeWriteGuard(protected)
    guard.install()
    try:
        assert guard.root == protected.resolve()
        assert guard.active is True
        with pytest.raises(PermissionError, match=r"runtime/state\.db"):
            (protected / "state.db").write_text("leak", encoding="utf-8")
        assert not (protected / "state.db").exists()
        assert guard.violations == ("state.db",)
    finally:
        guard.close()
    assert guard.active is False


def test_guard_allows_reads_and_writes_outside_the_protected_root(
    tmp_path: Path, pytestconfig
) -> None:
    root_conftest = _root_conftest(pytestconfig)
    protected = tmp_path / "runtime"
    protected.mkdir()
    existing = protected / "existing.txt"
    existing.write_text("readable", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    guard = root_conftest.RuntimeWriteGuard(protected)
    guard.install()
    try:
        assert existing.read_text(encoding="utf-8") == "readable"
        (outside / "allowed.txt").write_text("ok", encoding="utf-8")
        assert guard.violations == ()
    finally:
        guard.close()


def test_guard_keeps_the_bytecode_cache_exemption(tmp_path: Path, pytestconfig) -> None:
    root_conftest = _root_conftest(pytestconfig)
    protected = tmp_path / "runtime"
    package = protected / "pkg"
    package.mkdir(parents=True)
    cache = package / "__pycache__"
    guard = root_conftest.RuntimeWriteGuard(protected)
    guard.install()
    try:
        cache.mkdir()
        (cache / "module.cpython-312.pyc").write_bytes(b"bytecode")
        assert guard.violations == ()
    finally:
        guard.close()


def test_guard_blocks_sqlite_connections_into_the_protected_root(
    tmp_path: Path, pytestconfig
) -> None:
    root_conftest = _root_conftest(pytestconfig)
    protected = tmp_path / "runtime"
    protected.mkdir()
    database = protected / "orders.sqlite"
    guard = root_conftest.RuntimeWriteGuard(protected)
    guard.install()
    try:
        with pytest.raises(PermissionError, match=r"runtime/orders\.sqlite"):
            sqlite3.connect(database)
        assert not database.exists()
        assert guard.violations == ("orders.sqlite",)
    finally:
        guard.close()


def test_guard_blocks_delete_and_rename_into_or_out_of_the_root(
    tmp_path: Path, pytestconfig
) -> None:
    root_conftest = _root_conftest(pytestconfig)
    protected = tmp_path / "runtime"
    protected.mkdir()
    existing = protected / "existing.txt"
    existing.write_text("keep", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("outside", encoding="utf-8")
    guard = root_conftest.RuntimeWriteGuard(protected)
    guard.install()
    try:
        with pytest.raises(PermissionError, match=r"runtime/existing\.txt"):
            existing.unlink()
        with pytest.raises(PermissionError, match=r"runtime/existing\.txt"):
            existing.rename(tmp_path / "moved.txt")
        with pytest.raises(PermissionError, match=r"runtime/copied\.txt"):
            outside.rename(protected / "copied.txt")
        assert existing.read_text(encoding="utf-8") == "keep"
        assert outside.exists()
        assert not (protected / "copied.txt").exists()
        assert guard.violations == ("existing.txt", "copied.txt")
    finally:
        guard.close()


def test_another_process_can_write_while_the_guard_is_installed(
    tmp_path: Path, pytestconfig
) -> None:
    root_conftest = _root_conftest(pytestconfig)
    protected = tmp_path / "runtime"
    protected.mkdir()
    target = protected / "paper.sqlite-wal"
    guard = root_conftest.RuntimeWriteGuard(protected)
    guard.install()
    try:
        result = subprocess.run(
            [sys.executable, "-c",
             "from pathlib import Path; Path(__import__('sys').argv[1])"
             ".write_text('server', encoding='utf-8')", str(target)],
            capture_output=True, text=True, timeout=30,
        )
        assert result.returncode == 0, result.stderr
        assert target.read_text(encoding="utf-8") == "server"
        assert guard.violations == ()
    finally:
        guard.close()
```

- [ ] **Step 2: Run the new tests to verify they fail**

Run:

```bash
.venv/bin/python -m pytest tests/test_hermetic_runtime.py \
  -k 'guard_blocks or guard_allows or guard_keeps or another_process' -q
```

Expected: six selected tests fail with `AttributeError: module ... has no attribute 'RuntimeWriteGuard'` (or an equivalent missing class error). The existing snapshot test is not selected.

- [ ] **Step 3: Add `RuntimeWriteGuard` to `conftest.py`**

Add these imports:

```python
import sys
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit
```

Add this code after `_REPO_RUNTIME_DIR`:

```python
_WRITE_OPEN_FLAGS = (
    os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
)
_MUTATING_PATH_EVENTS: dict[str, tuple[int, ...]] = {
    "os.mkdir": (0,),
    "os.rmdir": (0,),
    "os.remove": (0,),
    "os.truncate": (0,),
    "os.rename": (0, 1),
    "os.symlink": (1,),
    "os.link": (1,),
}


def _resolved_path(value: Any) -> Path | None:
    if not isinstance(value, (str, bytes, os.PathLike)):
        return None
    try:
        return Path(os.fsdecode(os.fspath(value))).resolve()
    except (OSError, TypeError, ValueError):
        return None


def _sqlite_database_path(value: Any) -> Path | None:
    if isinstance(value, bytes):
        value = os.fsdecode(value)
    if isinstance(value, str):
        if value in ("", ":memory:"):
            return None
        if value.startswith("file:"):
            parts = urlsplit(value)
            if parse_qs(parts.query).get("mode") == ["memory"]:
                return None
            value = unquote(parts.path)
            if not value:
                return None
    return _resolved_path(value)


class RuntimeWriteGuard:
    """Reject mutations under one protected root made by this Python process."""

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root).resolve()
        self._active = False
        self._violations: list[str] = []

    @property
    def active(self) -> bool:
        return self._active

    @property
    def violations(self) -> tuple[str, ...]:
        return tuple(self._violations)

    def install(self) -> None:
        self._active = True
        sys.addaudithook(self._audit)

    def close(self) -> None:
        self._active = False

    def _protects(self, target: Path) -> bool:
        try:
            target.relative_to(self.root)
        except ValueError:
            return False
        if "__pycache__" in target.parts or target.suffix == ".pyc":
            return False
        return True

    def _event_targets(self, event: str, args: tuple[Any, ...]) -> tuple[Path, ...]:
        if event == "open":
            path, mode, flags = args
            mutates = (
                any(character in (mode or "") for character in "wax+")
                or bool((flags or 0) & _WRITE_OPEN_FLAGS)
            )
            if not mutates:
                return ()
            target = _resolved_path(path)
            return (target,) if target is not None else ()
        if event == "sqlite3.connect":
            target = _sqlite_database_path(args[0])
            return (target,) if target is not None else ()
        indexes = _MUTATING_PATH_EVENTS.get(event)
        if indexes is None:
            return ()
        targets: list[Path] = []
        for index in indexes:
            if index < len(args):
                target = _resolved_path(args[index])
                if target is not None:
                    targets.append(target)
        return tuple(targets)

    def _audit(self, event: str, args: tuple[Any, ...]) -> None:
        if not self._active:
            return
        for target in self._event_targets(event, args):
            if not self._protects(target):
                continue
            relative = target.relative_to(self.root).as_posix()
            if relative not in self._violations:
                self._violations.append(relative)
            raise PermissionError(
                f"test runtime isolation: blocked write to runtime/{relative}"
            )
```

- [ ] **Step 4: Run the guard tests to verify they pass**

Run:

```bash
.venv/bin/python -m pytest tests/test_hermetic_runtime.py \
  -k 'guard_blocks or guard_allows or guard_keeps or another_process' -q
```

Expected: `6 passed`.

- [ ] **Step 5: Lint the changed files**

Run:

```bash
.venv/bin/ruff check conftest.py tests/test_hermetic_runtime.py && git diff --check
```

Expected: no lint errors, no whitespace errors.

---

### Task 2: Replace the global snapshot with the installed guard

**Files:**
- Modify: `conftest.py`
- Test: `tests/test_hermetic_runtime.py`

**Interfaces:**
- Consumes: `RuntimeWriteGuard(root)`, `.install()`, `.close()`, `.violations`, `.active`, `.root` from Task 1.
- Produces: `runtime_dir_guard() -> RuntimeWriteGuard`, plus `runtime_dir_violations() -> list[str]` backed by the guard rather than filesystem snapshots.

- [ ] **Step 1: Replace the snapshot test with failing lifecycle tests**

In `tests/test_hermetic_runtime.py`, replace `test_the_guard_snapshot_detects_a_new_file` with:

```python
def test_pytest_configure_installs_the_repository_runtime_guard(pytestconfig) -> None:
    root_conftest = _root_conftest(pytestconfig)

    guard = root_conftest.runtime_dir_guard()

    assert guard.root == (_REPO_ROOT / "runtime").resolve()
    assert guard.active is True
```

- [ ] **Step 2: Run the lifecycle test to verify it fails**

Run:

```bash
.venv/bin/python -m pytest tests/test_hermetic_runtime.py \
  -k installs_the_repository -q
```

Expected: it fails because `runtime_dir_guard` does not exist yet.

- [ ] **Step 3: Replace snapshot state with the lifecycle guard in `conftest.py`**

Remove `_runtime_snapshot`, `snapshot_runtime_dir`, `changed_runtime_paths`, and the snapshot-based body of `runtime_dir_violations`. Replace the module globals and `runtime_dir_violations` with:

```python
#: The process-local write guard installed for this session.
_runtime_guard: RuntimeWriteGuard | None = None


def runtime_dir_guard() -> RuntimeWriteGuard:
    """Return the active guard protecting the repository's ``runtime/``."""
    assert _runtime_guard is not None, (
        "pytest_configure did not install the repository runtime guard"
    )
    return _runtime_guard


def runtime_dir_violations() -> list[str]:
    """Repository-runtime paths this pytest process attempted to mutate."""
    return [] if _runtime_guard is None else list(_runtime_guard.violations)
```

In `pytest_configure`, replace the snapshot globals/snapshot assignment with:

```python
    global _pinned_runtime_dir, _previous_runtime_dir, _runtime_guard
```

After the environment-variable verification and before returning, add:

```python
    _runtime_guard = RuntimeWriteGuard(_REPO_RUNTIME_DIR)
    _runtime_guard.install()
```

In `pytest_unconfigure`, replace the snapshot global cleanup with:

```python
    global _pinned_runtime_dir, _previous_runtime_dir, _runtime_guard
```

Before clearing `_pinned_runtime_dir`, close and clear the guard:

```python
    if _runtime_guard is not None:
        _runtime_guard.close()
        _runtime_guard = None
```

Update the `pytest_sessionfinish` message to describe attempted writes:

```python
    print("\ntest runtime isolation violation: pytest attempted to write into runtime/")
    for path in offenders:
        print(f"  runtime/{path}")
```

Update the module docstring's snapshot paragraph to say the guard is process-local and records attempted writes made through the pytest Python process; external server processes are outside its scope.

- [ ] **Step 4: Run the full hermetic-runtime test file**

Run:

```bash
.venv/bin/python -m pytest tests/test_hermetic_runtime.py -q
```

Expected: `12 passed` and exit code 0.

- [ ] **Step 5: Lint and check the patch**

Run:

```bash
.venv/bin/ruff check conftest.py tests/test_hermetic_runtime.py && git diff --check
```

Expected: all checks pass.

---

### Task 3: Verify the broader suite while the server stays running

**Files:**
- No production changes.

**Interfaces:**
- Consumes: the process-local guard from Task 2.
- Produces: regression evidence that the previously failing broader command exits cleanly with the server active.

- [ ] **Step 1: Confirm the server was not touched**

Run:

```bash
ps -p 60562 -o pid=,comm=
lsof runtime/paper/paper.sqlite-wal
```

Expected: PID 60562 is still present and still has `paper.sqlite-wal` open. Do not kill or restart it.

- [ ] **Step 2: Run the broader architecture/safety/research regression set**

Run:

```bash
.venv/bin/python -m pytest \
  tests/test_hermetic_runtime.py \
  tests/test_import_boundaries.py \
  tests/test_dependency_coverage.py \
  tests/test_guardrails.py \
  application/tests/test_safety.py \
  application/tests/test_backtest_runs.py \
  domain/tests/test_brain_jobs.py \
  analytics/tests/test_validation_report.py \
  execution/tests/test_brain_ledger.py \
  execution/tests/test_validation_report_store.py \
  trading/tests/interface/test_safety_route.py \
  trading/tests/interface/test_safety_wiring.py \
  trading/tests/interface/test_safety_adoption.py \
  interfaces/tests/test_brain_routes.py \
  interfaces/tests/agent/test_brain_cli.py \
  replay/tests/test_brain_loop.py \
  replay/tests/test_validation_entry_point.py \
  runtime/tests/test_boot_safety.py \
  runtime/tests/test_boot_rollback.py \
  runtime/tests/test_data_only_boot.py \
  -q
```

Expected: `521 passed`, exit code 0, and no `test runtime isolation violation` output. The count is the previous 492 passing checks plus 17 `test_backtest_runs.py` checks and 12 hermetic-runtime checks.

- [ ] **Step 3: Run import-layer contracts and focused lint**

Run:

```bash
.venv/bin/lint-imports
.venv/bin/ruff check conftest.py tests/test_hermetic_runtime.py
git diff --check
```

Expected: `Contracts: 15 kept, 0 broken`, Ruff passes, and no whitespace errors.

- [ ] **Step 4: Report evidence and limitations**

Report the fresh test count, guard behavior, server PID evidence, and whether any pre-existing Yahoo `change_pct` tests remain outside this command. Do not commit unless the user asks.
