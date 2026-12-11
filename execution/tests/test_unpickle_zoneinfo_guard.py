"""The journal unpickler admits ZoneInfo only via a getattr stand-in that is
refused for every other (object, name) pair."""
from __future__ import annotations

import os
import pickle
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from tradex_execution.sqlite_event_store import (
    ALLOWED_PICKLE_CLASSES,
    UnpickleSecurityError,
    _restricted_unpickle,
    _zoneinfo_pickle_getattr,
)


def _load(raw: bytes):
    return _restricted_unpickle(raw, ALLOWED_PICKLE_CLASSES)


def test_zoneinfo_datetime_round_trips() -> None:
    ts = datetime(2026, 12, 11, 9, 15, tzinfo=ZoneInfo("Asia/Kolkata"))
    for proto in (4, 5):  # proto 2 needs _codecs.encode for any datetime; unrelated
        out = _load(pickle.dumps(ts, protocol=proto))
        assert out == ts and out.tzinfo is ZoneInfo("Asia/Kolkata")


@pytest.mark.parametrize(
    ("obj", "name"),
    [
        (os, "system"),
        (ZoneInfo, "from_file"),
        (ZoneInfo, "__init__"),
        (ZoneInfo("UTC"), "_unpickle"),  # instance, not the class
        (datetime, "now"),
        (object, "__subclasses__"),
    ],
)
def test_guard_refuses_other_targets(obj: object, name: str) -> None:
    with pytest.raises(UnpickleSecurityError):
        _zoneinfo_pickle_getattr(obj, name)


def test_crafted_getattr_os_system_is_refused() -> None:
    # getattr(os, 'system')('echo pwned'): the os GLOBAL is refused first.
    raw = b"cbuiltins\ngetattr\n(cos\nsystem\nS'system'\ntR(S'echo pwned'\ntR."
    with pytest.raises(UnpickleSecurityError):
        _load(raw)


def test_crafted_getattr_on_allowlisted_class_is_refused() -> None:
    raw = (
        b"cbuiltins\ngetattr\n(czoneinfo\nZoneInfo\nS'from_file'\ntR."
    )
    with pytest.raises(UnpickleSecurityError):
        _load(raw)


def test_os_global_is_still_refused() -> None:
    with pytest.raises(UnpickleSecurityError):
        _load(b"cos\nsystem\n.")
