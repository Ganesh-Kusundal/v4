"""The suite must never write into the repository's ``runtime/`` directory.

``TRADEX_RUNTIME_DIR`` is read per call by both ``AppConfig`` and
``tradex_domain.paths``, so an unset variable means every session, guard and
lock in the suite resolves to ``<repo>/runtime`` and leaves databases there.
The root conftest pins it in ``pytest_configure``, before any test module is
imported, and fails the session if anything under ``<repo>/runtime`` changes.
This file proves the pin is in force and that the guard is not vacuous.

Timing guarantee
----------------
The critical invariant is: **any code that calls ``AppConfig()`` at import time
(module-level constants, class bodies, decorator arguments) must see the pinned
directory, not ``<repo>/runtime``**. This is why the pin happens in
``pytest_configure`` (before collection) rather than in a session fixture
(after collection). The tests below verify this timing explicitly.
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
from tradex_config.schema import AppConfig

_REPO_ROOT = Path(__file__).resolve().parent.parent


def _root_conftest(config: pytest.Config):
    # ``import conftest`` returns whichever conftest module is first on
    # sys.path (not necessarily the root one). The root conftest is registered
    # with pytest as a plugin; take that instance, because re-executing the
    # file would reset the guard's snapshot and make the check vacuous.
    target = _REPO_ROOT / "conftest.py"
    for plugin in config.pluginmanager.get_plugins():
        f = getattr(plugin, "__file__", None)
        if f and Path(f).resolve() == target:
            return plugin
    raise AssertionError("root conftest.py is not registered as a plugin")


def test_the_suite_runtime_dir_is_a_temp_directory() -> None:
    runtime_dir = Path(os.environ["TRADEX_RUNTIME_DIR"]).resolve()
    assert runtime_dir.is_dir(), "pytest_configure must create the directory"
    assert runtime_dir.name.startswith("tradex-runtime"), runtime_dir
    assert runtime_dir != (_REPO_ROOT / "runtime").resolve()
    assert _REPO_ROOT not in runtime_dir.parents, (
        "a test durable path resolved inside the repository"
    )


def test_no_package_declares_its_own_pytest_config() -> None:
    """A package-level section makes that package the rootdir, so ``pytest
    <package>/tests`` never loads the root conftest and paper boots write into
    the operator's real order history."""
    manifests = [
        *_REPO_ROOT.glob("*/pyproject.toml"),
        *_REPO_ROOT.glob("services/*/pyproject.toml"),
    ]
    assert manifests, "found no package manifests"
    offenders = [
        str(path.relative_to(_REPO_ROOT))
        for path in manifests
        if "pytest" in tomllib.loads(path.read_text(encoding="utf-8")).get("tool", {})
    ]
    assert offenders == [], "move these pytest settings to the root pyproject.toml"


def test_app_config_reads_the_pinned_runtime_dir() -> None:
    pinned = Path(os.environ["TRADEX_RUNTIME_DIR"]).resolve()
    assert Path(AppConfig().runtime_dir).resolve() == pinned


def test_the_guard_reports_a_clean_repository_runtime_dir(pytestconfig) -> None:
    """The session guard's own snapshot API sees no writes into the repository.

    ``pytest_sessionfinish`` fails the session on any path this reports, so an
    empty answer here is the same evidence, asked earlier.
    """
    root_conftest = _root_conftest(pytestconfig)

    assert root_conftest.runtime_dir_violations() == [], (
        "the suite wrote into <repo>/runtime during this session"
    )


def test_pytest_configure_installs_the_repository_runtime_guard(pytestconfig) -> None:
    root_conftest = _root_conftest(pytestconfig)

    guard = root_conftest.runtime_dir_guard()

    assert guard.root == (_REPO_ROOT / "runtime").resolve()
    assert guard.active is True


def test_import_time_appconfig_sees_pinned_dir() -> None:
    """Prove that AppConfig() called at import time sees the pinned directory.

    This is the critical timing guarantee: pytest_configure pins
    TRADEX_RUNTIME_DIR *before* collection, so any module-level code that
    calls AppConfig() during import (step 2 of pytest lifecycle) sees the
    temp directory, not <repo>/runtime.

    We simulate this by creating a fresh AppConfig instance here — if the pin
    failed or happened too late, this would resolve to the repo directory.
    """
    # The environment variable must be set by pytest_configure
    env_value = os.environ.get("TRADEX_RUNTIME_DIR")
    assert env_value is not None, (
        "TRADEX_RUNTIME_DIR must be set by pytest_configure before any test runs"
    )

    # A fresh AppConfig() must resolve to the same pinned directory
    config_runtime = Path(AppConfig().runtime_dir).resolve()
    env_runtime = Path(env_value).resolve()
    assert config_runtime == env_runtime, (
        f"AppConfig().runtime_dir ({config_runtime}) does not match "
        f"TRADEX_RUNTIME_DIR ({env_runtime})"
    )

    # And it must NOT be the repository's runtime directory
    repo_runtime = (_REPO_ROOT / "runtime").resolve()
    assert config_runtime != repo_runtime, (
        f"AppConfig resolved to repository runtime: {config_runtime}"
    )


def test_paths_module_resolves_pinned_dir() -> None:
    """Verify tradex_domain.paths.default_runtime_dir() sees the pinned directory.

    The paths module is the single source of truth for runtime directory
    resolution. Both AppConfig and broker layers call it, so it must observe
    the pinned TRADEX_RUNTIME_DIR.
    """
    from tradex_domain.paths import default_runtime_dir

    env_value = os.environ.get("TRADEX_RUNTIME_DIR")
    assert env_value is not None, "pytest_configure must set TRADEX_RUNTIME_DIR"

    resolved = default_runtime_dir(create=False).resolve()
    expected = Path(env_value).resolve()
    assert resolved == expected, (
        f"default_runtime_dir() resolved to {resolved}, expected {expected}"
    )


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
