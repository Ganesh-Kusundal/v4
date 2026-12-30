"""TRADEX_PAPER_STARTING_CASH sets the paper account's opening balance."""

from __future__ import annotations

from decimal import Decimal

import pytest

from tradex_brokers.paper.adapter import PaperBroker


def test_default_is_one_lakh(monkeypatch):
    monkeypatch.delenv("TRADEX_PAPER_STARTING_CASH", raising=False)
    assert PaperBroker()._cash == Decimal("100000")


def test_the_setting_replaces_the_default(monkeypatch):
    monkeypatch.setenv("TRADEX_PAPER_STARTING_CASH", "1000000")
    assert PaperBroker()._cash == Decimal("1000000")


def test_an_explicit_amount_wins_over_the_setting(monkeypatch):
    monkeypatch.setenv("TRADEX_PAPER_STARTING_CASH", "1000000")
    assert PaperBroker(starting_cash=Decimal("5000"))._cash == Decimal("5000")


@pytest.mark.parametrize("bad", ["ten lakh", "-5", "0", "NaN"])
def test_a_bad_amount_is_refused_not_ignored(monkeypatch, bad):
    monkeypatch.setenv("TRADEX_PAPER_STARTING_CASH", bad)
    with pytest.raises(ValueError, match="TRADEX_PAPER_STARTING_CASH"):
        PaperBroker()
