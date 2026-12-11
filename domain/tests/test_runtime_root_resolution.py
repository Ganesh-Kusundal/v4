"""The runtime root must not follow the launch directory.

``default_runtime_dir()`` used to take a relative ``TRADEX_RUNTIME_DIR``
verbatim, so the runtime root became current-directory relative again and
every launch directory forked its own token state, TOTP cooldowns and
instrument caches. The operator env file on this host holds
``TRADEX_RUNTIME_DIR=./runtime``, so the fork was live, not theoretical.

A relative value is now anchored to the repository root and reported, so the
answer is the same for every launch cwd. An absolute value is still honoured
exactly as written.
"""

from __future__ import annotations

import warnings
from pathlib import Path

from tradex_domain.paths import (
    DEFAULT_RUNTIME_DIR,
    REPO_ROOT,
    RUNTIME_DIR_ENV_VAR,
    default_runtime_dir,
)


def test_unset_resolves_to_the_repo_anchored_default(monkeypatch) -> None:
    monkeypatch.delenv(RUNTIME_DIR_ENV_VAR, raising=False)

    resolved = default_runtime_dir(create=False)

    assert resolved == DEFAULT_RUNTIME_DIR
    assert resolved == REPO_ROOT / "runtime"
    assert resolved.is_absolute()


def test_relative_value_is_anchored_to_the_repo_root(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv(RUNTIME_DIR_ENV_VAR, "./runtime")
    monkeypatch.chdir(tmp_path)

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        resolved = default_runtime_dir(create=False)

    assert resolved == REPO_ROOT / "runtime"
    assert resolved.is_absolute()
    assert any(RUNTIME_DIR_ENV_VAR in str(item.message) for item in caught), (
        "a relative value must be reported, not silently re-anchored"
    )


def test_relative_value_resolves_the_same_from_any_cwd(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv(RUNTIME_DIR_ENV_VAR, "./runtime")

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        monkeypatch.chdir(tmp_path)
        from_tmp = default_runtime_dir(create=False)
        monkeypatch.chdir(REPO_ROOT)
        from_repo = default_runtime_dir(create=False)

    assert from_tmp == from_repo
    # The equality alone would hold for a relative path too, so the
    # absoluteness is what pins the rule.
    assert from_tmp.is_absolute()
    assert from_repo.is_absolute()


def test_relative_value_creates_nothing_in_the_launch_directory(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.setenv(RUNTIME_DIR_ENV_VAR, "./runtime")
    monkeypatch.chdir(tmp_path)

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        default_runtime_dir(create=True)

    assert not (tmp_path / "runtime").exists()
    assert not (tmp_path / ".tradex_v4").exists()


def test_absolute_value_is_used_exactly_as_written(monkeypatch, tmp_path) -> None:
    target = tmp_path / "abs-runtime"
    monkeypatch.setenv(RUNTIME_DIR_ENV_VAR, str(target))

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        resolved = default_runtime_dir(create=False)

    assert resolved == target
    assert not caught, "an absolute value is not a misconfiguration"


def test_relative_value_with_parent_segments_is_normalised(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.setenv(RUNTIME_DIR_ENV_VAR, "./runtime/../runtime")
    monkeypatch.chdir(tmp_path)

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        resolved = default_runtime_dir(create=False)

    assert resolved == REPO_ROOT / "runtime"
    assert ".." not in str(resolved)


def test_home_relative_value_expands_to_an_absolute_path(monkeypatch) -> None:
    monkeypatch.setenv(RUNTIME_DIR_ENV_VAR, "~/tradex-runtime")

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        resolved = default_runtime_dir(create=False)

    assert resolved.is_absolute()
    assert resolved == Path(resolved).expanduser()
    assert not caught
