"""``LakeWriter.rename_symbol`` must refuse traversal symbol names.

The op builds ``symbol={src}``/``symbol={dst}`` paths and ``rmtree``'s the
source, so both names are validated before any path is constructed, moved,
or deleted — exactly like the lake code paths. (Was the rename_symbol.py
script test; the script is deleted under W1B T3 and the op is the surface.)
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pandas as pd
import pytest
from tradex_market_data.lake_writer import LakeWriter


def _parquet_with_symbol(path: Path, symbol: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(
        [{"timestamp": datetime(2024, 1, 2, 9, 15), "symbol": symbol, "open": 100}]
    ).to_parquet(path, index=False)


def test_rename_symbol_refuses_traversal_src_before_rmtree(tmp_path: Path) -> None:
    # Sentinel OUTSIDE the lake holding a real parquet. The literal
    # ``symbol=..`` intermediate is created so the OS can resolve the
    # ``..`` components (a prior traversal write creates exactly this);
    # unguarded, the op copies it into the lake then rmtree's it.
    sentinel = tmp_path / "sentinel"
    _parquet_with_symbol(sentinel / "data.parquet", "SENT")

    datalake = tmp_path / "data"
    (datalake / "ohlcv" / "symbol=..").mkdir(parents=True)

    writer = LakeWriter(root=datalake)
    with pytest.raises(ValueError):
        writer.rename_symbol("../../../../sentinel", "NEWSYM")

    assert (sentinel / "data.parquet").exists()
    assert not (datalake / "ohlcv" / "symbol=NEWSYM").exists()


def test_rename_symbol_refuses_traversal_dst_before_touching_lake(tmp_path: Path) -> None:
    datalake = tmp_path / "data"
    src_file = (
        datalake / "ohlcv" / "symbol=OLD" / "year=2024" / "month=01" / "data.parquet"
    )
    _parquet_with_symbol(src_file, "OLD")

    writer = LakeWriter(root=datalake)
    with pytest.raises(ValueError):
        writer.rename_symbol("OLD", "../../../../pwned")

    assert src_file.exists()
    assert not (tmp_path / "pwned").exists()
