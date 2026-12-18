"""Indicator compute endpoint tests — catalogue serving, alignment, nulls."""

from __future__ import annotations

import pytest

fastapi = pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402
from tradex_interfaces.fastapi_app import create_app  # noqa: E402


def _client() -> TestClient:
    return TestClient(create_app(session=None))


class TestCatalogueEndpoint:
    def test_catalogue_served(self):
        resp = _client().get("/api/analytics/indicators")
        assert resp.status_code == 200
        entries = resp.json()["indicators"]
        ids = {e["id"] for e in entries}
        assert {"sma", "ema", "rsi", "macd", "bollinger"} <= ids
        sma_entry = next(e for e in entries if e["id"] == "sma")
        assert sma_entry["placement"] == "overlay"
        assert sma_entry["params"][0]["default"] == 20


@pytest.mark.usefixtures("datalake_or_skip")
class TestComputeEndpoint:
    @pytest.fixture(autouse=True)
    def datalake_or_skip(self):
        from tradex_market_data.parquet_storage import ParquetStorage
        from tradex_market_data.paths import datalake_root

        store = ParquetStorage(datalake_root())
        if not store.symbols():
            pytest.skip("empty datalake")

    def _compute(self, body: dict):
        return _client().post("/api/analytics/indicators/compute", json=body)


    def test_warmup_is_null_not_nan(self):
        """Warmup region serializes as null — a bare NaN would break JSON."""
        resp = self._compute({
            "exchange": "NSE", "symbol": "RELIANCE", "interval": "5m",
            "id": "sma", "params": {"period": 200},
        })
        assert resp.status_code == 200
        points = resp.json()["points"]
        if not points:
            pytest.skip("no data")
        # With period 200 there must be leading nulls on any realistic window.
        assert points[0]["value"] is None

    def test_unknown_indicator_is_422(self):
        resp = self._compute({
            "exchange": "NSE", "symbol": "RELIANCE", "interval": "5m",
            "id": "does-not-exist",
        })
        assert resp.status_code == 422
        assert "unknown indicator" in resp.json()["error"]["message"]

    def test_unknown_param_is_422(self):
        resp = self._compute({
            "exchange": "NSE", "symbol": "RELIANCE", "interval": "5m",
            "id": "sma", "params": {"bogus": 1},
        })
        assert resp.status_code == 422

    def test_unsupported_interval_is_422(self):
        resp = self._compute({
            "exchange": "NSE", "symbol": "RELIANCE", "interval": "M", "id": "sma",
        })
        assert resp.status_code == 422

    def test_overlay_and_pane_indicators_both_computable(self):
        for indicator_id, params in (
            ("ema", {"period": 9}),
            ("rsi", {}),
            ("bollinger", {}),
            ("vwap", {}),
        ):
            resp = self._compute({
                "exchange": "NSE", "symbol": "RELIANCE", "interval": "15m",
                "id": indicator_id, "params": params,
            })
            assert resp.status_code == 200, (indicator_id, resp.text)


class TestComputeValidatesBeforeReadingTheLake:
    """A malformed request is malformed whatever bars the window holds.

    The default window (``from``/``to`` absent -> "now minus lookback")
    routinely covers no data at all, so the route used to answer 200 with
    ``points: []`` before ``compute_indicator`` ever ran — and the 422 it
    documents was unreachable for the default request shape. These tests
    pin the *ordering*, not the coverage: the windows below are empty by
    construction, so the lake read returns nothing in every environment.
    """

    #: Deliberately outside any datalake coverage: 1998 predates the lake.
    _EMPTY_WINDOW = {"from": 883612800, "to": 884688000}

    def _compute(self, body: dict):
        return _client().post("/api/analytics/indicators/compute", json=body)

    def _empty_window_body(self, **overrides) -> dict:
        return {
            "exchange": "NSE", "symbol": "RELIANCE", "interval": "5m",
            **self._EMPTY_WINDOW, **overrides,
        }


    def test_unknown_indicator_is_422_over_an_empty_window(self):
        resp = self._compute(self._empty_window_body(id="does-not-exist"))
        assert resp.status_code == 422, resp.text
        assert "unknown indicator" in resp.json()["error"]["message"]

    def test_unknown_param_is_422_over_an_empty_window(self):
        resp = self._compute(self._empty_window_body(id="sma", params={"bogus": 1}))
        assert resp.status_code == 422, resp.text

    def test_a_valid_indicator_over_an_empty_window_is_still_200(self):
        """The fix must not turn "no data" into an error."""
        resp = self._compute(self._empty_window_body(id="sma"))
        assert resp.status_code == 200, resp.text
        assert resp.json()["points"] == []
        assert resp.json()["meta"]["source"] == "none"

    def test_the_empty_window_cannot_500_on_an_indicator_that_needs_candles(self):
        """`vortex` indexes ``candles[0]`` and raises IndexError on ``[]``.

        Validating without computing is what keeps an empty window a 200 for
        every registered indicator, rather than a 500 for the handful that
        cannot compute over zero bars.
        """
        resp = self._compute(self._empty_window_body(id="vortex"))
        assert resp.status_code == 200, resp.text
        assert resp.json()["points"] == []
