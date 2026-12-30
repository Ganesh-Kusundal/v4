import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "application" / "tests"))
from test_desk_state_codec import rich_state  # noqa: E402
from tradex_application.desk.state_codec import DeskBlobError  # noqa: E402
from tradex_application.desk.workspace import DeskState  # noqa: E402
from tradex_interfaces.desk_store import (  # noqa: E402
    LAYOUT_ID,
    DeskStateStore,
    default_desk_db_path,
)
from tradex_interfaces.workspace_store import WorkspaceStore  # noqa: E402


def test_selection_log_records_each_status_change_once_and_survives_reopening(tmp_path):
    from datetime import datetime

    from tradex_interfaces.desk_store import SelectionLog

    path = tmp_path / "desk.sqlite"
    at = datetime(2026, 12, 30, 10, 5)
    log = SelectionLog(path)
    log.record({"DIXON": "REJECTED"}, at)
    log.record({"DIXON": "REJECTED"}, at.replace(minute=6))  # nothing changed: no row
    log.record({"DIXON": "FINAL_WATCHLIST"}, at.replace(minute=7))
    log.close()

    again = SelectionLog(path)
    again.record({"DIXON": "FINAL_WATCHLIST"}, at.replace(minute=8))  # known from the file
    again.record({}, at.replace(minute=9))  # dropped from the desk

    assert [(e["at"][11:16], e["symbol"], e["was"], e["now"]) for e in again.day("2026-12-30")] == [
        ("10:05", "DIXON", None, "REJECTED"),
        ("10:07", "DIXON", "REJECTED", "FINAL_WATCHLIST"),
        ("10:09", "DIXON", "FINAL_WATCHLIST", None),
    ]
    assert again.day("2026-12-29") == []


def test_empty_store_loads_a_blank_state(tmp_path):
    assert DeskStateStore(tmp_path / "desk.sqlite").load() == (DeskState(), 0)


def test_state_survives_reopening_the_file(tmp_path):
    a = DeskStateStore(tmp_path / "desk.sqlite")
    a.save(rich_state(), 7)
    a.close()
    state, rev = DeskStateStore(tmp_path / "desk.sqlite").load()
    assert rev == 7 and state.journal_entries == rich_state().journal_entries


def test_unreadable_blob_raises_and_is_left_untouched(tmp_path):
    path = tmp_path / "desk.sqlite"
    WorkspaceStore(path).put(LAYOUT_ID, {"v": 99, "state": {}}, None, True)
    with pytest.raises(DeskBlobError):
        DeskStateStore(path).load()
    assert WorkspaceStore(path).get(LAYOUT_ID)["data"] == {"v": 99, "state": {}}


def test_env_overrides_db_path(monkeypatch):
    monkeypatch.setenv("TRADEX_DESK_DB", "/x/d.sqlite")
    assert default_desk_db_path() == "/x/d.sqlite"
