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

The same hook snapshots ``<repo>/runtime`` and ``pytest_sessionfinish`` fails
the session if anything under it appeared or changed, so the next regression
of this class cannot pass quietly.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parent
_REPO_RUNTIME_DIR = _REPO_ROOT / "runtime"

#: The directory pinned for this session, created in ``pytest_configure``.
_pinned_runtime_dir: str | None = None
#: ``TRADEX_RUNTIME_DIR`` as it was before this session pinned it.
_previous_runtime_dir: str | None = None
#: ``<repo>/runtime`` contents at configure time, as ``path -> (mtime_ns, size)``.
_runtime_snapshot: dict[str, tuple[int, int]] | None = None


def snapshot_runtime_dir(root: Path | str | None = None) -> dict[str, tuple[int, int]]:
    """Map every file under *root* to ``(mtime_ns, size)``.

    *root* defaults to the repository's ``runtime/`` directory. Keys are paths
    relative to *root*, so a snapshot survives a differing absolute prefix.
    Directories are not recorded: only writes matter here, and an existing
    directory being re-created is not one. Bytecode caches are not recorded
    either — ``runtime/`` also holds the ``tradex_runtime`` *source*, so the
    interpreter rewrites a ``.pyc`` there whenever a module is edited. That is
    a build artefact of tracked source, not operator state, and failing the
    suite for it would make every edit to that package a red run.
    """
    base = _REPO_RUNTIME_DIR if root is None else Path(root)
    if not base.is_dir():
        return {}
    snapshot: dict[str, tuple[int, int]] = {}
    for path in base.rglob("*"):
        if not path.is_file() or "__pycache__" in path.parts or path.suffix == ".pyc":
            continue
        try:
            stat = path.stat()
        except OSError:  # deleted between the walk and the stat
            continue
        snapshot[str(path.relative_to(base))] = (stat.st_mtime_ns, stat.st_size)
    return snapshot


def changed_runtime_paths(
    before: dict[str, tuple[int, int]],
    after: dict[str, tuple[int, int]],
) -> list[str]:
    """Paths that are new or modified between two :func:`snapshot_runtime_dir`."""
    return sorted(
        path for path, signature in after.items() if before.get(path) != signature
    )


def runtime_dir_violations() -> list[str]:
    """Paths under the repository's ``runtime/`` that this session created or changed.

    Empty means the suite is hermetic with respect to the repository; a
    non-empty list is what :func:`pytest_sessionfinish` turns into a failed
    session.
    """
    if _runtime_snapshot is None:
        return []
    return changed_runtime_paths(_runtime_snapshot, snapshot_runtime_dir())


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
    global _pinned_runtime_dir, _previous_runtime_dir, _runtime_snapshot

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

    _runtime_snapshot = snapshot_runtime_dir()


def pytest_unconfigure(config: pytest.Config) -> None:
    """Restore the previous runtime root and drop the pinned directory."""
    global _pinned_runtime_dir, _previous_runtime_dir, _runtime_snapshot
    if _previous_runtime_dir is None:
        os.environ.pop("TRADEX_RUNTIME_DIR", None)
    else:
        os.environ["TRADEX_RUNTIME_DIR"] = _previous_runtime_dir
    _previous_runtime_dir = None
    if _pinned_runtime_dir is not None:
        shutil.rmtree(_pinned_runtime_dir, ignore_errors=True)
        _pinned_runtime_dir = None
    _runtime_snapshot = None


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """Fail the session if the suite wrote into ``<repo>/runtime``."""
    offenders = runtime_dir_violations()
    if not offenders:
        return
    print("\nhermeticity violation: the suite wrote into the repository's runtime/")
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
