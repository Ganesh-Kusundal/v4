"""AnalyticsConfig must honour $TRADEX_DATALAKE_ROOT (F14).

Other consumers resolve the datalake through ``tradex_market_data.paths``,
which honours the env override; the duckdb service defaulted to a
cwd-relative ``Path("data/ohlcv")`` wherever the process happened to start,
so the same lake was found or missed depending on cwd. The env-set default
is ``$TRADEX_DATALAKE_ROOT/ohlcv``; unset keeps the cwd-relative fallback,
and an explicit ``base_path`` always wins.
"""

from __future__ import annotations

from pathlib import Path

from duck_analytics.config import AnalyticsConfig


def test_default_uses_datalake_root_env(tmp_path, monkeypatch):
    root = tmp_path / "lake"
    monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(root))
    assert AnalyticsConfig().base_path == root / "ohlcv"


def test_default_falls_back_to_cwd_relative_without_env(monkeypatch):
    monkeypatch.delenv("TRADEX_DATALAKE_ROOT", raising=False)
    assert AnalyticsConfig().base_path == Path("data/ohlcv")


def test_explicit_base_path_wins_over_env(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(tmp_path / "lake"))
    explicit = tmp_path / "elsewhere"
    assert AnalyticsConfig(base_path=explicit).base_path == explicit
