"""Whole-lake stock scans leave out the index/ETF benchmarks stored beside them."""

from __future__ import annotations

from datetime import datetime

from tradex_interfaces.routes import lake_query


def test_benchmarks_are_not_part_of_the_stock_universe(tmp_path, monkeypatch) -> None:
    now = datetime.now()
    for symbol in ("RELIANCE", "NIFTY", "GOLDBEES"):
        month = f"month={now.month:02d}"
        part = tmp_path / "ohlcv" / f"symbol={symbol}" / f"year={now.year}" / month
        part.mkdir(parents=True)
        (part / "data.parquet").write_bytes(b"")
    monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(tmp_path))

    assert lake_query._lake_universe_symbols() == ["RELIANCE"]
    files, count = lake_query._recent_parquet_files(months_back=1)
    assert count == 1
    assert [f.split("symbol=")[1].split("/")[0] for f in files] == ["RELIANCE"]
    # Naming a benchmark still reads it: Market Overview depends on that.
    named, _ = lake_query._recent_parquet_files(months_back=1, symbols=["NIFTY"])
    assert len(named) == 1
