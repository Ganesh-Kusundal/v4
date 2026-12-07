"""Increment 4b regressions (Finding 10): one 09:15-anchored bucket policy.

Domain, SQL and the bulk provider must agree on intraday bucket membership:
09:20 belongs to the 09:15 bucket for M30 and H1 in all three (Report 2 F10
probe). Daily semantics stay IST-midnight; weekly (``1w``) is Monday-anchored
and now present in ``TF_TO_INTERVAL``.
"""

from __future__ import annotations

from datetime import datetime

import duckdb
import pytest
from tradex_domain.enums import Timeframe
from tradex_domain.timeframe import bucket_start, interval_seconds

from duck_analytics.resample import TF_TO_INTERVAL, resample_sql
from duck_analytics.rs_score import rs_score_sql


def _duck_bucket(interval: str, ts: str, *, origin: str | None = None) -> datetime:
    con = duckdb.connect()
    try:
        if origin is None:
            sql = f"SELECT time_bucket(INTERVAL '{interval}', TIMESTAMP '{ts}')"
        else:
            sql = (
                f"SELECT time_bucket(INTERVAL '{interval}', TIMESTAMP '{ts}', "
                f"TIMESTAMP '{origin}')"
            )
        return con.execute(sql).fetchone()[0]
    finally:
        con.close()


class TestAnchoredBuckets:
    @pytest.mark.parametrize(
        ("timeframe", "interval", "seconds"),
        [
            ("30m", "30 minutes", 1800),
            ("1h", "1 hour", 3600),
            ("15m", "15 minutes", 900),
            ("5m", "5 minutes", 300),
            ("1m", "1 minute", 60),
        ],
    )
    def test_sql_origin_matches_domain_at_0920(self, timeframe, interval, seconds):
        # 09:20 lands in the 09:15 bucket only for widths that do not divide
        # the 09:15 offset evenly (M30/H1 — Report 2 F10). M1/M5/M15 floor
        # to themselves and coincide with the unanchored grid; the uniform
        # origin keeps all five on the one domain grid regardless.
        expected = bucket_start(datetime(2026, 11, 6, 9, 20), seconds)
        sql = resample_sql(timeframe, "2026-11-06", "2026-11-06 23:59:59")
        fragment = f"time_bucket(INTERVAL '{interval}', ts, TIMESTAMP '1970-01-01 09:15:00')"
        assert fragment in sql
        got = _duck_bucket(interval, "2026-11-06 09:20:00", origin="1970-01-01 09:15:00")
        assert got == expected

    def test_daily_keeps_midnight_semantics(self):
        sql = resample_sql("1d", "2026-11-06", "2026-11-06 23:59:59")
        # Daily must NOT carry the 09:15 intraday origin: IST midnight is
        # the domain daily grid (timeframe.py daily branch).
        assert "time_bucket(INTERVAL '1 day', ts)" in sql
        assert _duck_bucket("1 day", "2026-11-06 09:20:00") == datetime(2026, 11, 6)  # noqa: E501
        assert bucket_start(datetime(2026, 11, 6, 9, 20), interval_seconds("1d")) == datetime(2026, 11, 6)  # noqa: E501

    def test_weekly_monday_anchor_matches_domain(self):
        assert TF_TO_INTERVAL["1w"] == "1 week"
        # Wednesday 2026-11-04 belongs to the week starting Monday 2026-11-02.
        assert bucket_start(datetime(2026, 11, 4, 9, 20), interval_seconds("1w")) == datetime(2026, 11, 2)  # noqa: E501
        sql = resample_sql("1w", "2026-11-02", "2026-11-08 23:59:59")
        fragment = "time_bucket(INTERVAL '1 week', ts, TIMESTAMP '1970-01-05 00:00:00')"
        assert fragment in sql
        got = _duck_bucket("1 week", "2026-11-04 09:20:00", origin="1970-01-05 00:00:00")
        assert got == datetime(2026, 11, 2)

    def test_weekly_interval_is_accepted(self):
        sql = resample_sql("1w", "2026-11-02", "2026-11-08")
        assert "1 week" in sql


class TestRsScoreAnchoring:
    def test_rs_m30_uses_session_origin(self):
        sql = rs_score_sql(
            end="2026-11-06 15:30:00", days=2, bars_per_day=13, interval="30 minutes"
        )
        fragment = "time_bucket(INTERVAL '30 minutes', ts, TIMESTAMP '1970-01-01 09:15:00')"
        assert fragment in sql

    def test_rs_h1_uses_session_origin(self):
        sql = rs_score_sql(
            end="2026-11-06 15:30:00", days=2, bars_per_day=7, interval="1 hour"
        )
        fragment = "time_bucket(INTERVAL '1 hour', ts, TIMESTAMP '1970-01-01 09:15:00')"
        assert fragment in sql

    def test_rs_15m_uses_session_origin(self):
        # 15m coincides with the unanchored grid, but the policy is uniform:
        # every intraday interval carries the same origin.
        sql = rs_score_sql(end="2026-11-06 15:30:00", interval="15 minutes")
        fragment = "time_bucket(INTERVAL '15 minutes', ts, TIMESTAMP '1970-01-01 09:15:00')"
        assert fragment in sql


class TestDomainBulkSqlParity:
    """Parity fixtures: domain == bulk == SQL at the session-open seam."""

    def test_session_open_seam_parity(self, service):
        # The synthetic lake serves 30 one-minute bars from 09:15 on
        # 2026-08-05. M30 must yield exactly the 09:15 bucket (open = first
        # bar, close = 30th bar) in SQL, and the domain grid must label the
        # 09:20 bar with that same 09:15 start.
        assert bucket_start(datetime(2026, 8, 5, 9, 20), interval_seconds("30m")) == datetime(2026, 8, 5, 9, 15)  # noqa: E501
        assert bucket_start(datetime(2026, 8, 5, 9, 44), interval_seconds("30m")) == datetime(2026, 8, 5, 9, 15)  # noqa: E501
        assert bucket_start(datetime(2026, 8, 5, 9, 45), interval_seconds("30m")) == datetime(2026, 8, 5, 9, 45)  # noqa: E501

        sql = resample_sql("30m", "2026-08-05", "2026-08-05 23:59:59", symbols=["TCS"])
        rows = service.execute(sql).rows
        assert len(rows) == 1
        sym, bucket, o, hi, lo, c, v, n = rows[0]
        assert sym == "TCS"
        assert bucket == datetime(2026, 8, 5, 9, 15)
        assert n == 30

    def test_h1_session_open_bucket(self, service):
        sql = resample_sql("1h", "2026-08-05", "2026-08-05 23:59:59", symbols=["TCS"])
        rows = service.execute(sql).rows
        assert [r[1] for r in rows] == [datetime(2026, 8, 5, 9, 15)]
        assert rows[0][7] == 30

    def test_bulk_provider_agrees_on_seam(self, service, lake):
        """BulkPrefetch (domain grid) and SQL label the same seam identically."""
        from tradex_domain.instruments import Equity
        from tradex_market_data.market_provider import BulkPrefetchMarketProvider

        inst = Equity.of("NSE", "TCS")
        bulk = BulkPrefetchMarketProvider(
            ["TCS"], datetime(2026, 8, 5), datetime(2026, 8, 5, 23, 59, 59),
            base_path=lake,
        )
        m30 = bulk.history(
            inst, Timeframe.M30, datetime(2026, 8, 5), datetime(2026, 8, 5, 23, 59, 59)
        )
        assert [c.timestamp for c in m30.candles] == [datetime(2026, 8, 5, 9, 15)]

        sql = resample_sql("30m", "2026-08-05", "2026-08-05 23:59:59", symbols=["TCS"])
        rows = service.execute(sql).rows
        assert [r[1] for r in rows] == [c.timestamp for c in m30.candles]
        # OHLCV agreement on the shared bucket.
        assert rows[0][2] == float(m30.candles[0].ohlc.open.value)
        assert rows[0][3] == float(m30.candles[0].ohlc.high.value)
        assert rows[0][4] == float(m30.candles[0].ohlc.low.value)
        assert rows[0][5] == float(m30.candles[0].ohlc.close.value)
        assert rows[0][6] == float(m30.candles[0].volume.value)
