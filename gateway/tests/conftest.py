"""Shared test guards: the importable ``support`` module, and no live transport."""

from __future__ import annotations

import sys
from collections.abc import Mapping
from pathlib import Path

import pytest
from tradex_gateway import yahoo as yahoo_module

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

from gateway_support import LiveTransportBlocked  # noqa: E402  (needs the path insert above)


def _refuse_live_transport(
    url: str, headers: Mapping[str, str]
) -> tuple[int, bytes, dict[str, str]]:
    """Stand-in for ``yahoo._urllib_transport``: no gateway test may open a socket."""
    raise LiveTransportBlocked(
        "a gateway test reached the real Yahoo transport; inject app.state.yahoo_transport "
        "or a Yahoo runtime into create_app instead"
    )


@pytest.fixture(autouse=True)
def _no_live_yahoo_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the only network-capable transport in this suite to a refusal.

    ``YahooBroker.__init__`` reads ``_urllib_transport`` off the module at build
    time, so patching the module attribute covers every runtime ``create_app``
    wires during a test. Tests that want an answer from Yahoo pass a fake
    transport (``app.state.yahoo_transport``) or an injected runtime; nothing in
    ``gateway/tests`` is allowed to talk to a provider.
    """
    monkeypatch.setattr(yahoo_module, "_urllib_transport", _refuse_live_transport)
