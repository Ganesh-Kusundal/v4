"""Root test bootstrap: pin every durable path to a temporary directory.

All workspace packages are installed editable by ``uv sync``, so no
``sys.path`` surgery is needed. ``TRADEX_RUNTIME_DIR`` is pinned **in
``pytest_configure``**, not in a session fixture: ``AppConfig`` and
``tradex_domain.paths`` resolve the variable per call, and a dozen test
modules freeze ``AppConfig()`` at *import* time, which is before any fixture
runs. Pinning in a fixture left those modules anchored to ``<repo>/runtime``
and wrote operator state into the repository. A test that wants the
repository-anchored default deletes the variable with ``monkeypatch.delenv``.

Why pytest_configure (not a fixture)?
--------------------------------------
Pytest's lifecycle is:

1. **pytest_configure** — called once, before any test module is imported
2. Collection — imports all test modules (module-level code runs here)
3. Session fixtures — created after collection completes
4. Test execution

If we pinned ``TRADEX_RUNTIME_DIR`` in a session-scoped fixture, step 2
would have already imported modules that call ``AppConfig()`` at module level
(e.g. ``_DEFAULT_CFG = AppConfig()``). Those calls would read the *unpinned*
environment variable and resolve to ``<repo>/runtime``, permanently anchoring
that module to the repository directory for the rest of the session.

By pinning in ``pytest_configure`` (step 1), we guarantee the variable is set
before *any* Python code in the test suite runs, including module-level
constants, class bodies, and decorator arguments.

The same hook installs a process-local Python audit guard that rejects and
records pytest writes under ``<repo>/runtime``. Writes made by another process,
such as a running server, are outside the guard's scope and do not fail tests.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

_REPO_ROOT = Path(__file__).resolve().parent
_REPO_RUNTIME_DIR = _REPO_ROOT / "runtime"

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

#: The directory pinned for this session, created in ``pytest_configure``.
_pinned_runtime_dir: str | None = None
#: ``TRADEX_RUNTIME_DIR`` as it was before this session pinned it.
_previous_runtime_dir: str | None = None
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


def pytest_configure(config: pytest.Config) -> None:
    """Pin the runtime root before any test module is imported.

    This hook runs **before collection**, which means before any test module
    is imported. That is critical: modules that call ``AppConfig()`` at import
    time (module-level constants, class bodies, decorator arguments) will see
    the pinned directory, not ``<repo>/runtime``.

    Raises
    ------
    AssertionError
        If the pin fails or if a previous session left the variable set in a
        way that would indicate incomplete cleanup.
    """
    global _pinned_runtime_dir, _previous_runtime_dir, _runtime_guard

    # Safety check: if we're being called twice in the same process (e.g.
    # multiple pytest.main() calls), refuse rather than silently leaking state.
    assert _pinned_runtime_dir is None, (
        "pytest_configure called twice without pytest_unconfigure; "
        "previous pinned dir: " + str(_pinned_runtime_dir)
    )

    _pinned_runtime_dir = tempfile.mkdtemp(prefix="tradex-runtime")
    _previous_runtime_dir = os.environ.get("TRADEX_RUNTIME_DIR")
    os.environ["TRADEX_RUNTIME_DIR"] = _pinned_runtime_dir

    # Verify the pin took effect immediately — this catches the case where
    # something else in the process overwrites the variable after we set it.
    assert os.environ.get("TRADEX_RUNTIME_DIR") == _pinned_runtime_dir, (
        "TRADEX_RUNTIME_DIR was overwritten between setting and verification"
    )

    _runtime_guard = RuntimeWriteGuard(_REPO_RUNTIME_DIR)
    _runtime_guard.install()


def pytest_unconfigure(config: pytest.Config) -> None:
    """Restore the previous runtime root and drop the pinned directory."""
    global _pinned_runtime_dir, _previous_runtime_dir, _runtime_guard
    if _previous_runtime_dir is None:
        os.environ.pop("TRADEX_RUNTIME_DIR", None)
    else:
        os.environ["TRADEX_RUNTIME_DIR"] = _previous_runtime_dir
    _previous_runtime_dir = None
    if _pinned_runtime_dir is not None:
        shutil.rmtree(_pinned_runtime_dir, ignore_errors=True)
        _pinned_runtime_dir = None
    if _runtime_guard is not None:
        _runtime_guard.close()
        _runtime_guard = None


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """Fail the session if pytest attempted to write into ``<repo>/runtime``."""
    offenders = runtime_dir_violations()
    if not offenders:
        return
    print("\ntest runtime isolation violation: pytest attempted to write into runtime/")
    for path in offenders:
        print(f"  runtime/{path}")
    if exitstatus == pytest.ExitCode.OK:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


@pytest.fixture(autouse=True)
def _release_leaked_writer_locks() -> None:
    """Drop live-writer lock files left in the pinned runtime dir.

    Every test in this process shares one pinned runtime dir, so a live
    boot whose test fails before ``session.stop()`` leaks the
    single-writer lock — same process, live pid — and every later live
    boot in the run then refuses with ``WriterLockHeldError``. The lock
    guards *processes*, not tests: a fresh test process would never see
    the leak. Removing the lock files between tests restores that
    isolation (the leaked fd keeps its flock on an unlinked inode,
    which blocks nobody).

    Journal-always (W1A) extends the same logic to the journal files
    themselves: every boot now replays the shared default journal, so
    fills/cash/kill-switch state written by earlier tests would leak
    into later boots. Deleting the pinned dir's sqlite journals before
    each test restores per-test isolation; no session-scoped boot
    fixtures exist in the suites (verified by grep), and within-test
    multi-boot persistence is unaffected (cleanup runs before the test).
    """
    if _pinned_runtime_dir is not None:
        _root = Path(_pinned_runtime_dir)
        for _path in list(_root.rglob("*.sqlite*")) + list(_root.rglob("*.db*")):
            _path.unlink(missing_ok=True)
    yield
    if _pinned_runtime_dir is None:
        return
    live_dir = Path(_pinned_runtime_dir) / "live"
    if live_dir.is_dir():
        for lock_file in live_dir.glob("*.writer.lock"):
            lock_file.unlink(missing_ok=True)


@pytest.fixture(scope="session")
def tradex_runtime_dir() -> str:
    """The runtime directory pinned for this session by ``pytest_configure``.

    This fixture exists so tests can *use* the pinned directory (e.g. to write
    test-specific state into it), but the actual pinning happens in
    ``pytest_configure``, **not** here. See the module docstring for why.

    The assertion below is a safety net: if pytest ever changes its lifecycle
    or if someone calls this fixture before pytest_configure runs, we fail
    loudly rather than returning None or the wrong directory.

    Returns
    -------
    str
        Absolute path to the temporary runtime directory for this session.

    Raises
    ------
    AssertionError
        If pytest_configure has not yet run (should never happen in normal
        pytest usage, but guards against manual fixture invocation or
        lifecycle changes).
    """
    assert _pinned_runtime_dir is not None, (
        "pytest_configure did not pin a runtime dir — "
        "this fixture must only be used during an active pytest session"
    )
    # Double-check that the environment variable still points to our pinned dir.
    # This catches the pathological case where something overwrote it after
    # pytest_configure but before this fixture was requested.
    env_value = os.environ.get("TRADEX_RUNTIME_DIR")
    assert env_value == _pinned_runtime_dir, (
        f"TRADEX_RUNTIME_DIR was overwritten: env={env_value!r}, "
        f"pinned={_pinned_runtime_dir!r}"
    )
    return _pinned_runtime_dir
