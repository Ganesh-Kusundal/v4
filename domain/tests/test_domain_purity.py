"""W2A T10: the resolvers are pure functions of their inputs; I/O is a thin shell."""

from __future__ import annotations

from pathlib import Path

import pytest

from tradex_domain import paths
from tradex_domain.universe import parse_universe_csv

CSV = "Symbol,Series,ISIN Code\nTCS,EQ,INE467B01029\nXYZ,N1,INE000000000\nINFY,BE,INE009A01021\n"


def test_runtime_dir_is_absolute_from_any_cwd(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.delenv(paths.RUNTIME_DIR_ENV_VAR, raising=False)
    seen = set()
    for cwd in (tmp_path, tmp_path.parent, Path("/")):
        monkeypatch.chdir(cwd)
        resolved = paths.default_runtime_dir(create=False)
        assert resolved.is_absolute()
        seen.add(resolved)
    assert len(seen) == 1  # same answer wherever the process was launched

    monkeypatch.setenv(paths.RUNTIME_DIR_ENV_VAR, "./runtime")
    with pytest.warns(RuntimeWarning):
        relative = paths.default_runtime_dir(create=False)
    assert relative.is_absolute() and relative == paths.REPO_ROOT / "runtime"


def test_resolve_runtime_dir_reads_only_the_mapping_it_is_given(tmp_path: Path) -> None:
    assert paths.resolve_runtime_dir({}) == paths.DEFAULT_RUNTIME_DIR
    assert paths.resolve_runtime_dir({paths.RUNTIME_DIR_ENV_VAR: str(tmp_path)}) == tmp_path
    assert not tmp_path.joinpath("anything").exists()  # resolving creates nothing


def test_parse_universe_csv_is_pure_and_keeps_cash_series_only() -> None:
    got = parse_universe_csv(CSV, "inline")
    assert [i.symbol for i in got] == ["TCS", "INFY"]


def test_parse_universe_csv_names_missing_columns() -> None:
    with pytest.raises(ValueError, match="missing required column"):
        parse_universe_csv("Name,Code\nx,y\n", "inline")
