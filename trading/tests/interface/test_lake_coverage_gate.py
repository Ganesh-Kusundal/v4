"""What the lake says the day it screened actually holds (T08 slice 2).

The intraday screener picks *which day to screen* with a coverage floor of
``max(25, universe_count // 4)`` (``lake_query.py:1012``, ``:1025``) over a
denominator that is a count of ``symbol=*`` directories (``:400-426``). The day
that clears that floor is then handed to the desk as ``as_of_date`` (``:1077``)
while ``full_coverage_date`` is popped (``:1060``) and never sent, so nothing in
the reply says how much of the counted universe held nothing that day.

These tests pin the disclosure half of that finding: one added response key
``coverage`` describing the selected day against the real partition list and the
bars actually recorded on it. The gate itself is untouched, so ``policy`` is the
honest label for what the floor is under C02 (blueprint:295): an exploratory
named subset, not a complete universe.

Two constraints this file is written around.

* No synthetic market data. Every asserted symbol-day comes from
  ``data/ohlcv/symbol=X/year=Y/month=M/data.parquet``. A case skips, naming the
  missing partition, when the recorded lake does not hold it.
* ``create_app`` is never called. It builds a ``WorkspaceStore`` against the
  developer's live ``runtime/`` directory (ledger §23, held as T42), so the
  screener function is exercised directly, plus one request through a bare app
  with only the lake router mounted.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import duckdb
import pytest

fastapi = pytest.importorskip("fastapi")

from tradex_interfaces.lake import intraday as lake_intraday  # noqa: E402
from tradex_interfaces.routes import lake_query as lake  # noqa: E402
from tradex_market_data.paths import BENCHMARK_SYMBOLS  # noqa: E402

_REPO = Path(__file__).resolve().parents[3]
_LAKE = _REPO / "data" / "ohlcv"

#: A session the recorded lake genuinely holds: 500 symbol partitions carry
#: ``year=2026/month=09``, and RELIANCE alone has 7,785 real one-minute bars in
#: that month. Used as a date the screener can be asked for directly.
_RECORDED_DATE = date(2026, 9, 30)
_SCAN_TIME = "09:50"

#: Every top-level key the reply carried before this slice. ``coverage`` is the
#: one addition; nothing here may appear or disappear.
_WIRE_KEYS = {
    "ok",
    "source",
    "as_of_date",
    "scan_time",
    "direction",
    "universe_count",
    "data_max_date",
    "expected_last_closed_date",
    "has_gap",
    "rows",
}
_ROW_KEYS = {
    "symbol",
    "date",
    "open_px",
    "scan_px",
    "prev_close",
    "prev_sma",
    "gap_pct",
    "pre_ret_pct",
    "rel_vol",
    "close_pos",
    "scan_volume",
    "avg_scan_volume",
    "day_rank",
}


def _recorded_members() -> list[str]:
    """Stock partitions on disk — the same directory listing the gate counts.

    Index and ETF benchmarks share the lake since 2026-12-14 and are not
    members of the screened universe, here or in the gate."""
    return sorted(
        name
        for p in _LAKE.glob("symbol=*")
        if p.is_dir() and "=" in p.name
        and (name := p.name.split("=", 1)[1]) not in BENCHMARK_SYMBOLS
    )


def _recorded_files_for(day: date) -> list[str]:
    return sorted(
        str(p)
        for p in _LAKE.glob(f"symbol=*/year={day.year}/month={day.month:02d}/*.parquet")
        if p.parts[-4].split("=", 1)[1] not in BENCHMARK_SYMBOLS
    )


def _recorded_symbols_holding(day: date, scan_time: str) -> set[str]:
    """Ground truth, read straight off the parquet, independent of the route.

    A member holds the day when it has a bar at or after 09:15 and at or before
    the scan minute, which is what the gate's own ``scan_agg`` counts. The oracle
    reads only that month's partitions; if the route ever counted a bar that
    lives outside its labelled ``year=/month=`` directory, these two sets would
    disagree and this file would say so.
    """
    files = _recorded_files_for(day)
    con = duckdb.connect()
    try:
        con.execute("SET enable_progress_bar = false;")
        con.execute("SET threads TO 4;")
        rows = con.execute(
            """
            SELECT DISTINCT symbol
            FROM read_parquet(?, hive_partitioning=true)
            WHERE timestamp::DATE = CAST(? AS DATE)
              AND timestamp::TIME >= TIME '09:15:00'
              AND timestamp::TIME <= CAST(? AS TIME)
            """,
            [files, day.isoformat(), f"{scan_time}:00"],
        ).fetchall()
        return {str(r[0]) for r in rows}
    finally:
        con.close()


@pytest.fixture(scope="module")
def recorded_lake() -> list[str]:
    """Real partitions only; skip (never seed) when the lake is not there."""
    members = _recorded_members()
    if not members:
        pytest.skip(f"no recorded datalake at {_LAKE}")
    if not _recorded_files_for(_RECORDED_DATE):
        pytest.skip(f"no recorded partitions for {_RECORDED_DATE.isoformat()}")
    if not _recorded_symbols_holding(_RECORDED_DATE, _SCAN_TIME):
        pytest.skip(
            f"recorded lake holds no {_SCAN_TIME} bar on "
            f"{_RECORDED_DATE.isoformat()}"
        )
    return members


@pytest.fixture(scope="module")
def requested_body(recorded_lake: list[str]) -> dict:
    mp = pytest.MonkeyPatch()
    mp.setenv("TRADEX_DATALAKE_ROOT", str(_REPO / "data"))
    try:
        return lake_intraday.run_intraday_screener_run(
            {
                "scan_time": _SCAN_TIME,
                "as_of_date": _RECORDED_DATE.isoformat(),
                "max_picks": 5,
            }
        )
    finally:
        mp.undo()


@pytest.fixture(scope="module")
def gate_body(recorded_lake: list[str]) -> dict:
    """No ``as_of_date``: the quarter floor chooses the day the desk is told."""
    mp = pytest.MonkeyPatch()
    mp.setenv("TRADEX_DATALAKE_ROOT", str(_REPO / "data"))
    try:
        return lake_intraday.run_intraday_screener_run({"scan_time": _SCAN_TIME, "max_picks": 5})
    finally:
        mp.undo()


def test_the_response_says_how_much_of_the_counted_universe_the_day_holds(
    requested_body: dict,
) -> None:
    assert requested_body["ok"] is True
    assert requested_body["rows"], "recorded date screened to an empty list"
    coverage = requested_body["coverage"]
    assert coverage["instruments"] == requested_body["universe_count"]
    assert (
        coverage["with_data"] + len(coverage["without_data"])
        == coverage["instruments"]
    )
    assert coverage["selected_date"] == requested_body["as_of_date"]
    assert coverage["date_source"] == "requested"
    # The gate is still the selector in this slice, so the day it names is an
    # exploratory subset, not a qualified universe.
    assert coverage["policy"] == "exploratory_named_subset"


def test_the_disclosed_counts_are_the_recorded_bars(
    requested_body: dict, recorded_lake: list[str]
) -> None:
    """Not a relabel of the directory count: the numbers are read off disk."""
    coverage = requested_body["coverage"]
    holding = _recorded_symbols_holding(_RECORDED_DATE, _SCAN_TIME)
    assert holding, "oracle found no recorded bar"
    assert coverage["with_data"] == len(holding)
    assert coverage["without_data"] == sorted(set(recorded_lake) - holding)
    assert coverage["with_data"] < coverage["instruments"] or not coverage[
        "without_data"
    ]


def test_the_gate_selected_day_is_disclosed_on_the_same_terms(
    gate_body: dict, recorded_lake: list[str]
) -> None:
    coverage = gate_body["coverage"]
    selected = coverage["selected_date"]
    assert selected == gate_body["as_of_date"]
    assert coverage["date_source"] == "gate_selected"
    assert coverage["instruments"] == gate_body["universe_count"] == len(recorded_lake)
    assert (
        coverage["with_data"] + len(coverage["without_data"])
        == coverage["instruments"]
    )
    # The disclosed day really clears the floor it was selected by, and the
    # floor is a quarter of the counted universe, so the gap between the two is
    # exactly what the desk used to be blind to.
    floor = max(25, gate_body["universe_count"] // 4)
    assert coverage["with_data"] >= floor
    assert coverage["with_data"] == len(
        _recorded_symbols_holding(date.fromisoformat(str(selected)), _SCAN_TIME)
    )


def test_the_floor_rewrote_the_day_and_the_reply_now_says_so(
    gate_body: dict, recorded_lake: list[str]
) -> None:
    """Keeps the disclosure honest rather than merely present.

    ``data_max_date`` is the newest day the route read; ``as_of_date`` is the day
    the desk is handed. On the recorded lake they differ, and the gap is the
    floor's doing: the newer day holds fewer instruments than
    ``max(25, universe_count // 4)`` and the gate stepped back over it. Before
    this slice nothing in the reply distinguished that substitution from a day
    the caller asked for, because ``full_coverage_date`` was popped on the way
    out. An assertion that ``date_source`` merely belongs to a three-value set
    would survive the field being hard-coded, so the exact value is pinned here.
    """
    coverage = gate_body["coverage"]
    newest = gate_body["data_max_date"]
    assert newest, "the recorded lake exposes no ceiling day to reason about"
    if date.fromisoformat(newest) <= date.fromisoformat(str(coverage["selected_date"])):
        pytest.skip(
            f"recorded lake holds nothing past {coverage['selected_date']}, "
            "so the gate's substitution is not exhibited; never seeded instead"
        )

    floor = max(25, gate_body["universe_count"] // 4)
    skipped = _recorded_symbols_holding(date.fromisoformat(newest), _SCAN_TIME)
    assert len(skipped) < floor, (
        f"{newest} holds {len(skipped)} of {gate_body['universe_count']} counted "
        f"instruments, at or above the floor of {floor}, so the gate would not "
        f"have stepped back from it to {coverage['selected_date']}"
    )

    # The day the floor did admit is itself barely half of what was counted.
    assert coverage["with_data"] < coverage["instruments"]
    assert coverage["without_data"], "a quarter floor cannot report a complete day"
    assert coverage["without_data"] == sorted(coverage["without_data"])
    assert set(coverage["without_data"]) <= set(recorded_lake)
    assert all(isinstance(s, str) for s in coverage["without_data"])
    assert isinstance(coverage["with_data"], int)
    assert isinstance(coverage["instruments"], int)


def test_the_existing_wire_fields_did_not_move(requested_body: dict) -> None:
    assert set(requested_body) == _WIRE_KEYS | {"coverage"}
    for key in (
        "as_of_date",
        "universe_count",
        "data_max_date",
        "expected_last_closed_date",
        "has_gap",
        "rows",
    ):
        assert key in requested_body
    assert "full_coverage_date" not in requested_body
    assert requested_body["rows"]
    assert set(requested_body["rows"][0]) == _ROW_KEYS


def test_the_router_ships_the_added_key_without_dropping_anything(
    requested_body: dict, recorded_lake: list[str]
) -> None:
    """The bare-router wire check: ``coverage`` reaches the client, not just the dict."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(lake.router)
    with TestClient(app) as client:
        resp = client.post(
            "/api/lake/intraday-screener/run",
            json={
                "scan_time": _SCAN_TIME,
                "as_of_date": _RECORDED_DATE.isoformat(),
                "max_picks": 5,
            },
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert set(body) == set(requested_body)
    assert body["coverage"]["policy"] == "exploratory_named_subset"
    assert body["coverage"]["instruments"] == len(recorded_lake)
