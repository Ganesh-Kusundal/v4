"""depth_presence: time-weighted share of the session at each book depth."""

from __future__ import annotations

import gzip
import importlib.util
import io
import json
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

_SCRIPT = Path(__file__).resolve().parent.parent / "depth_presence.py"
_spec = importlib.util.spec_from_file_location("depth_presence", _SCRIPT)
assert _spec and _spec.loader
m = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(m)

IST = ZoneInfo("Asia/Kolkata")
DAY = date(2026, 12, 24)
OPEN = int(datetime(2026, 12, 24, 9, 15, tzinfo=IST).timestamp() * 1000)


def _tick(ms: int, levels: int) -> bytes:
    book = {"buy": [{"price": 1, "quantity": 1}] * levels, "sell": []}
    return json.dumps(
        {"k": "tick", "t": OPEN + ms, "tick": {"instrumentId": "X", "depth": book}},
        separators=(",", ":"),
    ).encode()


def test_time_is_credited_to_the_current_book_and_capped() -> None:
    lines = [_tick(-1000, 5), _tick(0, 20), _tick(3000, 1), _tick(4000, 20), _tick(60_000, 20)]
    # 3 s at 20 levels, 1 s at 1 level, then 56 s of silence capped at 10 s
    assert m.presence(lines, {"X"}, DAY)["X"] == pytest.approx({20: 1300 / 14, 1: 100 / 14})


def test_a_tape_cut_mid_line_is_read_and_a_silent_id_is_shown(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    no_book = json.dumps(
        {"k": "tick", "t": OPEN + 1000, "tick": {"instrumentId": "X"}}, separators=(",", ":")
    ).encode()
    buf = io.BytesIO()
    f = gzip.GzipFile(fileobj=buf, mode="wb")
    f.write(_tick(0, 20) + b"\n" + no_book + b"\n" + _tick(4000, 20) + b"\n")
    f.write(_tick(5000, 20)[:-10])
    f.flush()  # no close: the file has no gzip trailer, like a live recording
    tape = tmp_path / "tape.ndjson.gz"
    tape.write_bytes(buf.getvalue())

    m.main([str(tape), "--day", DAY.isoformat(), "X", "Y"])

    assert capsys.readouterr().out.splitlines() == [
        "X  credited 4 s of 22500 s (0.0%)",
        "   20 levels   25.0%",
        "    0 levels   75.0%",
        "Y  credited 0 s of 22500 s (0.0%)",
    ]


def test_credit_stops_at_the_close() -> None:
    close = (6 * 60 + 15) * 60_000  # 15:30, as ms after the open
    lines = [_tick(close - 2000, 20), _tick(close - 1000, 1), _tick(close + 5000, 20)]
    assert m.presence(lines, {"X"}, DAY)["X"] == pytest.approx({20: 50.0, 1: 50.0})


def test_a_feed_that_stops_shows_how_little_of_the_session_it_covers(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tape = tmp_path / "tape.ndjson.gz"
    with gzip.open(tape, "wb") as f:
        f.writelines(_tick(ms, 20) + b"\n" for ms in range(0, 225_001, 9000))

    m.main([str(tape), "--day", DAY.isoformat(), "X"])

    assert capsys.readouterr().out.splitlines() == [
        "X  credited 225 s of 22500 s (1.0%)",
        "   20 levels  100.0%",
    ]
