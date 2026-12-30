"""Chart history endpoint tests — datalake precedence, resample parity, IST edge."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

fastapi = pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402
from tradex_interfaces.fastapi_app import create_app  # noqa: E402

pytest.importorskip("pandas")


def _client() -> TestClient:
    return TestClient(create_app(session=None))


class TestHistoryContract:




    def test_timestamps_are_utc_seconds_of_ist_wall_clock(self):
        """A bar's chart time is the UTC epoch of the same wall clock read as IST."""
        from zoneinfo import ZoneInfo

        from tradex_interfaces.backtest_support import ist_to_utc_seconds

        ist = ZoneInfo("Asia/Kolkata")
        # 09:15 IST == 03:45 UTC (IST is UTC+5:30, no DST).
        expected = int(datetime(2026, 7, 15, 3, 45, tzinfo=UTC).timestamp())
        assert ist_to_utc_seconds(datetime(2026, 7, 15, 9, 15)) == expected
        assert int(
            datetime(2026, 7, 15, 9, 15).replace(tzinfo=ist).timestamp()
        ) == expected

    def test_aware_utc_stamp_keeps_its_instant(self):
        """Aware input is converted, not relabelled as IST.

        09:15Z is 14:45 IST, so its epoch is the 09:15Z epoch (09:15 UTC),
        NOT the 03:45Z epoch that naive 09:15 IST maps to; and 03:45Z — the
        same instant as 09:15 IST — maps to that 03:45Z epoch.
        """
        from tradex_interfaces.backtest_support import ist_to_utc_seconds

        assert ist_to_utc_seconds(
            datetime(2026, 7, 15, 9, 15, tzinfo=UTC)
        ) == int(datetime(2026, 7, 15, 9, 15, tzinfo=UTC).timestamp())
        assert ist_to_utc_seconds(
            datetime(2026, 7, 15, 3, 45, tzinfo=UTC)
        ) == int(datetime(2026, 7, 15, 3, 45, tzinfo=UTC).timestamp())


# ---------------------------------------------------------------------------
# fixture helpers
# ---------------------------------------------------------------------------


def _bar(candle) -> dict:
    from tradex_interfaces.backtest_support import ist_to_utc_seconds

    return {
        "time": ist_to_utc_seconds(candle.timestamp),
        "open": float(candle.ohlc.open.value),
        "high": float(candle.ohlc.high.value),
        "low": float(candle.ohlc.low.value),
        "close": float(candle.ohlc.close.value),
        "volume": float(candle.volume.value),
    }
