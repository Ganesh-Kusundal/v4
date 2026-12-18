"""Service configuration — paths and resource limits.

Defaults match the datalake layout written by ``ParquetStorage``
(``data/ohlcv/symbol=…/year=…/month=…/data.parquet``). The service reads the
same files; it never writes them.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field, replace
from datetime import date
from glob import iglob
from pathlib import Path

MARKET_OPEN = "09:15:00"
MARKET_CLOSE = "15:30:00"

#: Env var naming the datalake root override (F14), defined once here so the
#: read below carries no inline env-name literal.
_DATALAKE_ROOT_ENV_VAR = "TRADEX_DATALAKE_ROOT"


def _default_base_path() -> Path:
    """``$TRADEX_DATALAKE_ROOT/ohlcv`` when set, else cwd-relative fallback.

    Resolved at construction (not import) so the env override other consumers
    honour (``tradex_market_data.paths``) applies however the process started,
    instead of a literal that only works from the repo root (F14).
    """
    root = os.environ.get(_DATALAKE_ROOT_ENV_VAR)
    if root:
        return Path(root) / "ohlcv"
    return Path("data/ohlcv")


#: A symbol is interpolated into a path glob, so it may not carry glob or quote characters.
_SAFE_SYMBOL = re.compile(r"[A-Za-z0-9._&-]+")


def months_between(start: date, end: date) -> tuple[tuple[int, int], ...]:
    """Every (year, month) from ``start`` to ``end`` inclusive, for a scoped config."""
    out: list[tuple[int, int]] = []
    year, month = start.year, start.month
    while (year, month) <= (end.year, end.month):
        out.append((year, month))
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return tuple(out)


@dataclass(frozen=True, slots=True)
class AnalyticsConfig:
    """Paths + guardrails for the analytics connection."""

    #: Repo-root-relative or absolute path to the ``ohlcv`` hive root.
    #: Defaults to ``$TRADEX_DATALAKE_ROOT/ohlcv`` when set (F14).
    base_path: Path = field(default_factory=_default_base_path)
    #: DuckDB memory cap — a runaway cross join must not starve the host.
    memory_limit: str = "4GB"
    #: DuckDB thread cap.
    threads: int = 4
    #: Default row cap for query results (server-enforced LIMIT).
    default_row_limit: int = 1000
    #: Hard ceiling for any query's row limit.
    max_row_limit: int = 50_000
    #: Wall-clock budget per query in seconds.
    statement_timeout_s: float = 60.0
    #: Scope of the views. Empty means the whole lake. DuckDB spends seconds on
    #: the ~27,000-file listing before any partition filter can prune it
    #: (measured 2026-12-13: 11-16s through ``**``, 0.25s for one month), so a
    #: caller that knows which symbols or months it needs says so here and the
    #: views are built over only those partitions.
    symbols: tuple[str, ...] = ()
    months: tuple[tuple[int, int], ...] = ()

    @property
    def glob(self) -> str:
        """Glob pattern over every partition's data.parquet."""
        return str(Path(self.base_path) / "**" / "data.parquet")

    def globs(self) -> list[str]:
        """The partition globs the views read: one for the whole lake, or one
        per scoped (symbol, month) that exists. A scoped glob matching nothing
        is dropped, because DuckDB fails the whole list on one empty pattern;
        an empty result means the scope holds no data at all."""
        for symbol in self.symbols:
            if not _SAFE_SYMBOL.fullmatch(symbol):
                raise ValueError(f"invalid symbol in scope: {symbol!r}")
        base = Path(self.base_path)
        symbols = [f"symbol={s}" for s in self.symbols] or ["symbol=*"]
        months = [f"year={int(y)}/month={int(m):02d}" for y, m in self.months] or [
            "year=*/month=*"
        ]
        patterns = [str(base / s / ym / "data.parquet") for s in symbols for ym in months]
        if not self.symbols and not self.months:
            return patterns
        return [pattern for pattern in patterns if next(iglob(pattern), None) is not None]

    def resolve_base(self, repo_hint: Path | None = None) -> AnalyticsConfig:
        """Return a config whose base_path exists relative to *repo_hint*.

        The MCP server may start from any cwd; when the default relative
        path does not exist, walk up from *repo_hint* looking for a
        directory that has the store.
        """
        if Path(self.base_path).exists():
            return self
        if repo_hint is None:
            return self
        probe = Path(repo_hint).resolve()
        for candidate in (probe, *probe.parents):
            resolved = candidate / self.base_path
            if resolved.exists():
                return replace(self, base_path=resolved)
        return self


__all__ = ["AnalyticsConfig", "MARKET_OPEN", "MARKET_CLOSE", "months_between"]
