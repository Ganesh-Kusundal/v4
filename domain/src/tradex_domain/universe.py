"""Universe — load Nifty index constituent CSVs → Equity instruments.

CSV columns: Company Name, Industry, Symbol, Series, ISIN Code
Maps the ``Symbol`` column to :class:`Equity`, attaching CSV ISIN/series on
``meta`` for connect-time resolve.

Why this lives in ``tradex_domain`` and not ``tradex_market_data``
------------------------------------------------------------------
Loading a universe is a *pure domain* concern: it reads a checked-in CSV and
maps rows onto domain value objects. It touches no datalake, no parquet, no
broker, and no network. It used to live in ``tradex_market_data``, and that
placement was the only thing making ``strategy`` depend on the datalake
package just to get two plain functions::

    strategy.scanners.nifty500_technical -> tradex_market_data.universe

which closed the ring ``market_data -> replay -> strategy -> market_data``.
Extracting the module to domain removes the edge entirely; the
``tradex_market_data.universe`` shim was deleted on 2026-10-22, so this is the
only import path. This is the same reason ``NSETradingCalendar`` moved.

Do not move it back: any package that reaches across into
``tradex_market_data`` for a pure function re-opens the cycle, and
``tests/test_import_boundaries.py::test_no_unknown_import_cycles_between_packages``
will fail. Import from ``tradex_domain.universe`` instead.
"""

from __future__ import annotations

import csv
import io
from pathlib import Path

from tradex_domain.enums import ExchangeId
from tradex_domain.instruments import Equity, InstrumentMeta
from tradex_domain.value_objects import InstrumentId, normalize_symbol

_NSE = "NSE"

# ponytail: repo root is 4 levels up from this file
# (tradex_domain → src → domain → repo)
_DEFAULT_CSV_DIR = Path(__file__).resolve().parents[3] / "Dependencies"
UNIVERSE_CSV_DIR = _DEFAULT_CSV_DIR

# EQ = normal delivery, BE = trade-to-trade (both cash segment)
CASH_SERIES = frozenset({"EQ", "BE"})


def _parse_rows(text: str, source: str) -> list[dict[str, str]]:
    """Parse Nifty constituent CSV text into row dicts.

    Task 20 item 6 (fail-loud loading):
    - ``Symbol``/``Series`` headers are required; a missing/renamed
      column raises listing what is missing instead of silently
      producing an empty (or all-skipped) universe.
    """
    reader = csv.DictReader(io.StringIO(text, newline=""))
    fields = reader.fieldnames or []
    missing = [h for h in ("Symbol", "Series") if h not in fields]
    if missing:
        raise ValueError(
            f"Universe CSV {source} is missing required column(s): "
            f"{', '.join(missing)} (found: {', '.join(fields)})"
        )
    return list(reader)


def parse_universe_csv(text: str, source: str) -> list[Equity]:
    """Pure: CSV text -> cash-segment ``Equity`` instruments (no file access).

    ``meta.isin`` / ``meta.extra['series']`` come from the CSV when present.
    *source* only labels error messages.
    """
    instruments: list[Equity] = []
    seen_isins: dict[str, str | None] = {}
    for row in _parse_rows(text, source):
        symbol = normalize_symbol(str(row.get("Symbol") or ""))
        series = str(row.get("Series") or "").strip().upper()
        if series not in CASH_SERIES:
            continue
        # Task 20 item 6: a blank symbol on a cash row raises rather than
        # building Equity(symbol="") — that is the ``symbol=`` partition
        # whose history silently resolves to the wrong security. Raise
        # (not skip): a skipped row hides vendor breakage, and the cash
        # series filter above already discharged the non-cash rows.
        if not symbol:
            raise ValueError(
                f"Universe CSV {source} has a blank Symbol on a "
                f"cash-series row: {row!r}"
            )
        isin = (row.get("ISIN Code") or row.get("ISIN") or "").strip().upper() or None
        # Duplicate symbols: identical rows dedupe to the first;
        # conflicting ISINs are two different securities under one
        # trading symbol and must fail loud instead of last-wins.
        if symbol in seen_isins:
            if seen_isins[symbol] != isin:
                raise ValueError(
                    f"Universe CSV {source} lists symbol {symbol} with "
                    f"conflicting ISINs ({seen_isins[symbol]!r} vs {isin!r})"
                )
            continue
        seen_isins[symbol] = isin
        instruments.append(Equity(
            instrument_id=InstrumentId.equity(_NSE, symbol),
            symbol=symbol,
            exchange=ExchangeId(_NSE),
            meta=InstrumentMeta(isin=isin, extra={"series": series} if series else {}),
        ))
    return instruments


def load_universe(
    name: str = "nifty50",
    csv_dir: Path | str | None = None,
) -> list[Equity]:
    """Load a Nifty index constituents CSV and return Equity instruments.

    The one file read in this module; parsing is :func:`parse_universe_csv`.
    ``utf-8-sig`` so a BOM export does not turn the header into ``\\ufeffSymbol``.
    """
    csv_dir = Path(csv_dir) if csv_dir else _DEFAULT_CSV_DIR
    csv_path = csv_dir / f"{name}_list.csv"
    if not csv_path.exists():
        raise FileNotFoundError(f"Universe CSV not found: {csv_path}")
    return parse_universe_csv(csv_path.read_text(encoding="utf-8-sig"), str(csv_path))


def universe_industries(
    name: str = "nifty500",
    csv_dir: Path | str | None = None,
) -> dict[str, str]:
    """Symbol (upper) -> Industry for cash-series rows; blank Industry omitted."""
    csv_dir = Path(csv_dir) if csv_dir else _DEFAULT_CSV_DIR
    csv_path = csv_dir / f"{name}_list.csv"
    if not csv_path.exists():
        raise FileNotFoundError(f"Universe CSV not found: {csv_path}")
    out: dict[str, str] = {}
    for row in _parse_rows(csv_path.read_text(encoding="utf-8-sig"), str(csv_path)):
        symbol = normalize_symbol(str(row.get("Symbol") or ""))
        industry = str(row.get("Industry") or "").strip()
        if symbol and industry and str(row.get("Series") or "").strip().upper() in CASH_SERIES:
            out[symbol] = industry
    return out


def available_universes(csv_dir: Path | str | None = None) -> list[str]:
    """Return the names of all universe CSVs available on disk."""
    csv_dir = Path(csv_dir) if csv_dir else _DEFAULT_CSV_DIR
    return sorted(
        p.stem.removesuffix("_list")
        for p in csv_dir.glob("nifty*_list.csv")
    )


__all__ = [
    "CASH_SERIES",
    "UNIVERSE_CSV_DIR",
    "available_universes",
    "load_universe",
    "parse_universe_csv",
]
