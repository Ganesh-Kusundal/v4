"""Tests for enhanced CorporateActionStore — typed actions.

Task 20 item 8: ``adjust_series`` was deleted (zero production callers,
not exported from ``tradex_market_data``; it adjusted every candle by
the cumulative ratio ignoring ex-dates, i.e. double-adjusted
post-split bars). The guard test below pins its absence so it cannot
creep back unexamined.
"""

from __future__ import annotations

import pytest
from tradex_market_data.corporate_actions import CorporateAction, CorporateActionStore


class TestAddTypedAndGet:
    def test_add_typed_and_get(self):
        store = CorporateActionStore()
        action = CorporateAction(
            instrument="NSE_RELIANCE",
            action_type="DIVIDEND",
            ex_date="2024-06-15",
            amount=10.0,
        )
        store.add_typed(action)
        result = store.get_typed("NSE_RELIANCE")
        assert len(result) == 1
        assert result[0].instrument == "NSE_RELIANCE"
        assert result[0].action_type == "DIVIDEND"
        assert result[0].amount == 10.0


class TestGetTypedFilterByType:
    def test_get_typed_filter_by_type(self):
        store = CorporateActionStore()
        store.add_typed(CorporateAction("NSE_TCS", "DIVIDEND", "2024-06-01", amount=5.0))
        store.add_typed(CorporateAction("NSE_TCS", "SPLIT", "2024-07-01", ratio=2.0))
        store.add_typed(CorporateAction("NSE_TCS", "DIVIDEND", "2024-09-01", amount=3.0))

        dividends = store.get_typed("NSE_TCS", action_type="DIVIDEND")
        assert len(dividends) == 2
        assert all(a.action_type == "DIVIDEND" for a in dividends)

        splits = store.get_typed("NSE_TCS", action_type="SPLIT")
        assert len(splits) == 1
        assert splits[0].ratio == 2.0


class TestAdjustSeriesRemoved:
    def test_adjust_series_no_longer_exists(self):
        assert not hasattr(CorporateActionStore, "adjust_series")


class TestCorporateActionFrozen:
    def test_corporate_action_frozen(self):
        action = CorporateAction("NSE_TCS", "DIVIDEND", "2024-06-01")
        with pytest.raises(AttributeError):
            action.instrument = "NSE_REL"  # type: ignore[misc]

