"""R10: operator scripts must not destroy or overwrite the real lake. tmp_path lakes only."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
from tradex_market_data.universe_sync import UniverseSyncManager

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _lake(tmp_path: Path, symbols) -> Path:
    for s in symbols:
        (tmp_path / "ohlcv" / f"symbol={s}").mkdir(parents=True)
    return tmp_path


class _Registry:
    def provider_key(self, iid):
        return None  # definitively absent from the master


class _Broker:
    registry = _Registry()


class _BrokenRegistry:
    def provider_key(self, iid):
        raise RuntimeError("master unavailable")


def _csv(tmp_path: Path) -> Path:
    d = tmp_path / "csv"
    d.mkdir()
    (d / "u_list.csv").write_text(
        "Company Name,Industry,Symbol,Series,ISIN Code\n"
        "A,x,KEEPME,EQ,INE000000001\n"
    )
    return d


def test_diff_is_pure_and_does_not_move_or_write(tmp_path):
    lake = _lake(tmp_path / "lake", ["KEEPME", "GONE"])
    mgr = UniverseSyncManager(_Broker(), None, csv_dir=_csv(tmp_path), datalake_root=lake)
    delta = mgr.diff_universe("u")
    assert delta.removed == ["GONE"]
    assert (lake / "ohlcv" / "symbol=GONE").exists()
    assert not (lake / "archived").exists()
    assert not (lake / ".universe_metadata.json").exists()


def test_unresolvable_lookup_keeps_data(tmp_path):
    lake = _lake(tmp_path / "lake", ["KEEPME", "GONE"])
    broker = _Broker()
    broker.registry = _BrokenRegistry()
    mgr = UniverseSyncManager(broker, None, csv_dir=_csv(tmp_path), datalake_root=lake)
    mgr.refresh_universe("u")
    assert (lake / "ohlcv" / "symbol=GONE").exists()


def test_no_broker_keeps_data(tmp_path):
    lake = _lake(tmp_path / "lake", ["KEEPME", "GONE"])
    UniverseSyncManager(
        None, None, csv_dir=_csv(tmp_path), datalake_root=lake
    ).refresh_universe("u")
    assert (lake / "ohlcv" / "symbol=GONE").exists()


def test_seed_requires_root():
    seed = _load("seed_e2e_datalake")
    with pytest.raises(SystemExit):
        seed.main(["--days", "1"])


def test_seed_refuses_real_lake_root(monkeypatch, tmp_path):
    """L0.3 bypass fix: refusal is at/under the resolved lake root, not
    exact-equality only — ``<lake>/ohlcv`` and deeper evaded the old guard."""
    seed = _load("seed_e2e_datalake")
    real = tmp_path / "real"
    monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(real))
    for bad in (real, real / "ohlcv", real / "ohlcv" / "symbol=RELIANCE"):
        with pytest.raises(SystemExit):
            seed.main(["--root", str(bad), "--force"])
    assert not real.exists()


def test_seed_refuses_root_under_default_lake(monkeypatch, tmp_path):
    """With no env override, a root under ``datalake_root()`` is refused too."""
    seed = _load("seed_e2e_datalake")
    fake_lake = tmp_path / "lake"
    monkeypatch.setattr(seed, "datalake_root", lambda: fake_lake)
    with pytest.raises(SystemExit):
        seed.main(["--root", str(fake_lake / "ohlcv"), "--force"])
    assert not (fake_lake / "ohlcv").exists()


def test_seed_writes_to_scratch_root(tmp_path):
    seed = _load("seed_e2e_datalake")
    assert seed.main(["--root", str(tmp_path / "scratch"), "--days", "1"]) == 0
