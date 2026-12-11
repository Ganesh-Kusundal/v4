"""Shared test guards for market_data tests (moved from gateway/tests/conftest.py, W3B T1).

Inserts this directory so ``gateway_support`` (moved here) is importable, and
refuses live Yahoo transport in every market_data test.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping
from pathlib import Path

import pytest
from tradex_market_data import yahoo as yahoo_module

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)
if str(Path(__file__).resolve().parent / "feed") not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent / "feed"))

from gateway_support import LiveTransportBlocked  # noqa: E402


def _refuse_live_transport(
    url: str, headers: Mapping[str, str]
) -> tuple[int, bytes, dict[str, str]]:
    """Stand-in for ``yahoo._urllib_transport``: no test may open a socket."""
    raise LiveTransportBlocked(
        "a test reached the real Yahoo transport; inject a fake transport instead"
    )


@pytest.fixture(autouse=True)
def _no_live_yahoo_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(yahoo_module, "_urllib_transport", _refuse_live_transport)
