"""``tradex lake rescale``: move one symbol's pre-split history to the new price level.

It overwrites history, so most of these tests are about the runs it must
refuse: a second run, a wrong ratio, a wrong date.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest
from tradex_interfaces import cli_lake
from tradex_market_data.lake_writer import LakeWriter
from tradex_market_data.parquet_storage import ParquetStorage

SPLIT = date(2026, 8, 4)  # a Tuesday; the Monday shares its August file


def _bars(first: datetime, price: float, minutes: int, volume: int) -> pd.DataFrame:
    return pd.DataFrame({
        "symbol": "X", "exchange": "NSE", "kind": "equity", "timeframe": "1m",
        "timestamp": [first + timedelta(minutes=i) for i in range(minutes)],
        "open": price, "high": price + 10, "low": price - 10, "close": price,
        "volume": volume,
    })


@pytest.fixture
def lake(tmp_path: Path) -> Path:
    """A 20-for-1 split on 4 August, stored unadjusted."""
    ParquetStorage(tmp_path).upsert(pd.concat([
        _bars(datetime(2026, 7, 31, 9, 15), 2000.0, 3, 7),
        _bars(datetime(2026, 7, 31, 15, 30), 2020.0, 1, 7),
        _bars(datetime(2026, 8, 3, 9, 15), 2001.0, 2, 7),
        _bars(datetime(2026, 8, 4, 9, 15), 101.0, 2, 140),
    ], ignore_index=True))
    return tmp_path


def _stored(lake: Path) -> pd.DataFrame:
    return ParquetStorage(lake).read(symbols=["X"]).sort_values("timestamp").reset_index(drop=True)


def _files(lake: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(lake)): p.read_bytes() for p in sorted(lake.rglob("*.parquet"))
    }


def test_apply_scales_every_bar_before_the_date_and_no_other(lake: Path) -> None:
    before = _stored(lake)

    LakeWriter(root=lake).rescale("X", before=SPLIT, ratio=20, apply=True)

    after = _stored(lake)
    old = before["timestamp"] < pd.Timestamp(SPLIT)
    for col in ("open", "high", "low", "close"):
        assert after.loc[old, col].tolist() == (before.loc[old, col] / 20).tolist()
    assert after.loc[old, "volume"].tolist() == [140] * 6
    assert after["volume"].dtype == before["volume"].dtype
    pd.testing.assert_frame_equal(after[~old], before[~old])
    unscaled = ["symbol", "exchange", "kind", "timeframe", "timestamp"]
    pd.testing.assert_frame_equal(after[unscaled], before[unscaled])


def test_dry_run_reports_and_writes_nothing(lake: Path) -> None:
    lock = lake / ".lake.lock"
    lock.unlink(missing_ok=True)
    before = _files(lake)

    report = LakeWriter(root=lake).rescale("X", before=SPLIT, ratio=20)

    assert (report.files, report.rows, report.days) == (2, 6, 2)
    assert (report.close_before, report.open_after) == (2001.0, 101.0)
    assert report.backup is None
    assert _files(lake) == before
    assert not lock.exists()  # so it also runs where the lake is read-only


def test_apply_keeps_the_original_files_outside_the_stored_history(lake: Path) -> None:
    originals = sorted(_files(lake).values())

    report = LakeWriter(root=lake).rescale("X", before=SPLIT, ratio=20, apply=True)

    assert report.backup is not None
    assert lake / "ohlcv" not in report.backup.parents
    assert sorted(p.read_bytes() for p in report.backup.rglob("*.parquet")) == originals


def test_a_second_run_is_refused(lake: Path) -> None:
    writer = LakeWriter(root=lake)
    writer.rescale("X", before=SPLIT, ratio=20, apply=True)
    after_first = _files(lake)

    with pytest.raises(ValueError, match="does not look like"):
        writer.rescale("X", before=SPLIT, ratio=20, apply=True)

    assert _files(lake) == after_first


@pytest.mark.parametrize(("before", "ratio"), [
    (SPLIT, 10),                  # wrong ratio
    (SPLIT, 1 / 20),              # upside down
    (date(2026, 8, 3), 20),       # a date with no price step
    (date(2026, 7, 1), 20),       # nothing stored before it
    (date(2026, 9, 1), 20),       # nothing stored after it
    (SPLIT, 0), (SPLIT, -20), (SPLIT, 1), (SPLIT, float("nan")), (SPLIT, float("inf")),
])
def test_a_wrong_date_or_ratio_is_refused(lake: Path, before: date, ratio: float) -> None:
    stored = _files(lake)

    with pytest.raises(ValueError):
        LakeWriter(root=lake).rescale("X", before=before, ratio=ratio, apply=True)

    assert _files(lake) == stored


def test_a_small_bonus_already_applied_is_refused(tmp_path: Path) -> None:
    """1.1 sits inside the price-move tolerance of 1.0; it must not scale twice."""
    ParquetStorage(tmp_path).upsert(pd.concat([
        _bars(datetime(2026, 8, 3, 9, 15), 110.0, 1, 7),
        _bars(datetime(2026, 8, 4, 9, 15), 100.0, 1, 7),
    ], ignore_index=True))
    writer = LakeWriter(root=tmp_path)
    writer.rescale("X", before=SPLIT, ratio=1.1, apply=True)

    with pytest.raises(ValueError, match="does not look like"):
        writer.rescale("X", before=SPLIT, ratio=1.1, apply=True)


def test_a_failed_swap_leaves_the_stored_history_in_place(
    lake: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    stored = _files(lake)
    real = Path.rename
    calls: list[Path] = []

    def _rename(self: Path, target: Path) -> Path:
        calls.append(self)
        if len(calls) == 2:
            raise OSError("disk trouble")
        return real(self, target)

    monkeypatch.setattr(Path, "rename", _rename)
    with pytest.raises(OSError, match="disk trouble"):
        LakeWriter(root=lake).rescale("X", before=SPLIT, ratio=20, apply=True)

    assert _files(lake) == stored


def test_an_unsafe_or_unknown_symbol_is_refused(lake: Path) -> None:
    writer = LakeWriter(root=lake)
    with pytest.raises(ValueError):
        writer.rescale("../../x", before=SPLIT, ratio=20, apply=True)
    with pytest.raises(FileNotFoundError):
        writer.rescale("NOPE", before=SPLIT, ratio=20, apply=True)


def test_the_command_is_a_dry_run_until_apply(lake: Path, capsys) -> None:
    argv = ["rescale", "--symbol", "x", "--before", "2026-08-04", "--ratio", "20",
            "--data-root", str(lake)]
    stored = _files(lake)

    assert cli_lake.main(argv) == 0
    assert "pass --apply" in capsys.readouterr().out
    assert _files(lake) == stored

    assert cli_lake.main([*argv, "--apply"]) == 0
    assert "original kept at" in capsys.readouterr().out
    assert _stored(lake)["close"].iloc[0] == 100.0

    assert cli_lake.main([*argv, "--apply"]) == 1
    assert "does not look like" in capsys.readouterr().out
