"""Two packets for one side in one Dhan depth frame: the later book wins.

Every depth-20 packet is a complete side (header message length 332 = 12 + 20
levels of 16 bytes), so a repeat is a newer snapshot, not more levels. Joining
them gave books of up to 40 levels with stale prices, crossed against the
other side.
"""

from __future__ import annotations

import math
import struct
from decimal import Decimal

import pytest
from tradex_domain.instruments import Equity
from tradex_domain.market import Depth

from tradex_brokers.dhan.depth_parser import HEADER_SIZE, _parse_levels
from tradex_brokers.dhan.ws_streams import DhanDepthStreamBackend

_BID, _ASK = 41, 51
_SECURITY_ID = 2885


class _Registry:
    def provider_key(self, instrument_id):
        return str(_SECURITY_ID)

    def resolve(self, key: str):
        return Equity.of("NSE", "RELIANCE").instrument_id if key == str(_SECURITY_ID) else None


def _prices(code: int, best: float) -> list[float]:
    step = -0.05 if code == _BID else 0.05
    return [round(best + i * step, 2) for i in range(20)]


def _packet(code: int, best: float) -> bytes:
    header = struct.pack("<HBBII", 332, code, 1, _SECURITY_ID, 0)
    return header + b"".join(struct.pack("<dII", p, 75, 1) for p in _prices(code, best))


@pytest.mark.parametrize(
    ("code", "older", "other", "newer"),
    [(_BID, 100.0, 99.5, 99.0), (_ASK, 99.0, 99.5, 100.0)],
    ids=["bids", "asks"],
)
def test_later_packet_replaces_the_side(
    code: int, older: float, other: float, newer: float
) -> None:
    backend = DhanDepthStreamBackend(
        token_provider=lambda: "tok", client_id="CID", registry=_Registry(), reconnect=False
    )
    seen: list[Depth] = []
    backend._depth_handlers["h"] = seen.append  # noqa: SLF001 - no socket needed
    other_code = _ASK if code == _BID else _BID

    backend.feed_raw(_packet(code, older) + _packet(other_code, other) + _packet(code, newer))

    (depth,) = seen
    repeated, single = (depth.bids, depth.asks) if code == _BID else (depth.asks, depth.bids)
    assert [p.value for p, _ in repeated] == [Decimal(str(p)) for p in _prices(code, newer)]
    assert [p.value for p, _ in single] == [Decimal(str(p)) for p in _prices(other_code, other)]
    assert depth.bids[0][0].value < depth.asks[0][0].value


def _chunk(levels: list[tuple[float, int]]) -> bytes:
    return bytes(HEADER_SIZE) + b"".join(struct.pack("<dII", p, q, 1) for p, q in levels)


@pytest.mark.parametrize("bad", [-1.0, 0.0, 0.004, math.nan, math.inf])
def test_a_level_with_an_invalid_price_is_skipped(bad: float) -> None:
    levels = _parse_levels(_chunk([(100.5, 75), (bad, 75), (100.4, 50)]), 3)
    assert [(p.value, q.value) for p, q in levels] == [
        (Decimal("100.5"), Decimal("75")),
        (Decimal("100.4"), Decimal("50")),
    ]


def test_a_side_with_only_invalid_levels_is_empty() -> None:
    assert _parse_levels(_chunk([(-1.0, 75), (math.nan, 10)]), 2) == []
