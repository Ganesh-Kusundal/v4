"""``trading/scripts/rename_symbol.py`` must refuse traversal symbol names.

The script builds ``symbol={src}``/``symbol={dst}`` paths and
``shutil.rmtree``'s the source with no validation (review residual on
remediation task 4). Operator CLI, same privilege as the shell — this is
consistency hardening: refuse before any path is constructed, moved, or
deleted, exactly like the lake code paths.
"""

from __future__ import annotations

import importlib.util
from datetime import datetime
from pathlib import Path

import pandas as pd

_REPO_ROOT = Path(__file__).resolve().parents[3]
_SCRIPT_PATH = _REPO_ROOT / "trading" / "scripts" / "rename_symbol.py"


def _rename_script_module():
    spec = importlib.util.spec_from_file_location(
        "rename_symbol_operator_script", _SCRIPT_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _parquet_with_symbol(path: Path, symbol: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(
        [{"timestamp": datetime(2024, 1, 2, 9, 15), "symbol": symbol, "open": 100}]
    ).to_parquet(path, index=False)


def test_rename_symbol_refuses_traversal_src_before_rmtree(tmp_path: Path) -> None:
    # Sentinel OUTSIDE the lake holding a real parquet. The literal
    # ``symbol=..`` intermediate is created so the OS can resolve the
    # ``..`` components (a prior traversal write creates exactly this);
    # unguarded, the script copies it into the lake then rmtree's it.
    sentinel = tmp_path / "sentinel"
    _parquet_with_symbol(sentinel / "data.parquet", "SENT")

    datalake = tmp_path / "data"
    (datalake / "ohlcv" / "symbol=..").mkdir(parents=True)

    module = _rename_script_module()
    result = module.main([
        "--from", "../../../../sentinel",
        "--to", "NEWSYM",
        "--data-root", str(datalake),
    ])

    assert result != 0
    assert (sentinel / "data.parquet").exists()
    assert not (datalake / "ohlcv" / "symbol=NEWSYM").exists()


def test_rename_symbol_refuses_traversal_dst_before_touching_lake(tmp_path: Path) -> None:
    datalake = tmp_path / "data"
    src_file = (
        datalake / "ohlcv" / "symbol=OLD" / "year=2024" / "month=01" / "data.parquet"
    )
    _parquet_with_symbol(src_file, "OLD")

    module = _rename_script_module()
    result = module.main([
        "--from", "OLD",
        "--to", "../../../../pwned",
        "--data-root", str(datalake),
    ])

    assert result != 0
    assert src_file.exists()
    assert not (tmp_path / "pwned").exists()
