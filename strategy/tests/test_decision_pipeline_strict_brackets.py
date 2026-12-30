"""Tests for the strict_brackets guard against gap-through-stop entries."""

from __future__ import annotations

import logging
from decimal import Decimal

import pytest
from tradex_domain import Equity, OrderSide, Price
from tradex_domain.execution import BracketOrderRequest
from tradex_strategy.core.brackets import STOP_KEY, TARGET_KEY
from tradex_strategy.core.decision_pipeline import DecisionPipeline
from tradex_strategy.core.signal_builder import build_signal
from tradex_strategy.core.sizing import unconfigured_sizer

INSTRUMENT = Equity.of("NSE", "RELIANCE")


def test_strict_brackets_refuses_gap_through_stop_buy(caplog) -> None:
    sizer = unconfigured_sizer()
    sig = build_signal(INSTRUMENT, OrderSide.BUY, "ema_cross_up", stop=1020.0, target=5000.0)
    with caplog.at_level(logging.WARNING):
        req = DecisionPipeline(sizer, strict_brackets=True).build_request(
            sig, Price(Decimal("1007.0")), "ema_cross_long"
        )
    assert req is None
    assert "gap_through_stop" in caplog.text


def test_strict_brackets_can_be_turned_off() -> None:
    sizer = unconfigured_sizer()
    sig = build_signal(INSTRUMENT, OrderSide.BUY, "ema_cross_up", stop=1020.0, target=5000.0)
    req = DecisionPipeline(sizer, strict_brackets=False).build_request(
        sig, Price(Decimal("1007.0")), "ema_cross_long"
    )
    assert req is not None and not isinstance(req, BracketOrderRequest)


def test_strict_brackets_allows_valid_bracket_and_unbracketed_signals() -> None:
    sizer = unconfigured_sizer()
    valid = build_signal(INSTRUMENT, OrderSide.BUY, "ema_cross_up", stop=990.0, target=1050.0)
    plain = build_signal(INSTRUMENT, OrderSide.BUY, "sma_cross")
    pipe = DecisionPipeline(sizer, strict_brackets=True)
    assert isinstance(
        pipe.build_request(valid, Price(Decimal("1000.0")), "ema_cross_long"),
        BracketOrderRequest,
    )
    assert pipe.build_request(plain, Price(Decimal("1000.0")), "sma_cross") is not None


def test_strict_brackets_refuses_gap_through_stop_sell() -> None:
    sizer = unconfigured_sizer()
    sig = build_signal(INSTRUMENT, OrderSide.SELL, "ema_cross_down", stop=990.0, target=900.0)
    req = DecisionPipeline(sizer, strict_brackets=True).build_request(
        sig, Price(Decimal("1000.0")), "ema_cross_short"
    )
    assert req is None


@pytest.mark.parametrize(
    ("metadata", "accepted"),
    [({STOP_KEY: 990.0}, True), ({STOP_KEY: 1010.0}, False), ({TARGET_KEY: 1050.0}, False)],
)
def test_strict_brackets_on_a_single_level(metadata, accepted) -> None:
    sig = build_signal(INSTRUMENT, OrderSide.BUY, "ema_cross_up", metadata=metadata)
    req = DecisionPipeline(unconfigured_sizer(), strict_brackets=True).build_request(
        sig, Price(Decimal("1000.0")), "ema_cross_long"
    )
    assert (req is not None) is accepted


@pytest.mark.parametrize(
    ("metadata", "reason"),
    [
        ({STOP_KEY: 1010.0}, "gap_through_stop"),
        ({STOP_KEY: 1010.0, TARGET_KEY: 1050.0}, "gap_through_stop"),
        ({STOP_KEY: 990.0, TARGET_KEY: 995.0}, "target_behind_entry"),
        ({TARGET_KEY: 1050.0}, "no_usable_stop"),
        ({STOP_KEY: float("nan"), TARGET_KEY: 1050.0}, "no_usable_stop"),
    ],
)
def test_the_strict_refusal_names_its_cause(metadata, reason, caplog) -> None:
    sig = build_signal(INSTRUMENT, OrderSide.BUY, "x", metadata=metadata)
    with caplog.at_level(logging.WARNING):
        req = DecisionPipeline(unconfigured_sizer()).build_request(
            sig, Price(Decimal("1000.0")), "s"
        )
    assert req is None
    assert f"refused x — {reason} " in caplog.text


def test_build_signal_keeps_a_lone_stop_and_refuses_a_lone_target() -> None:
    sig = build_signal(INSTRUMENT, OrderSide.BUY, "x", stop=990.0)
    assert sig.bracket is not None and sig.bracket.target is None
    with pytest.raises(ValueError):
        build_signal(INSTRUMENT, OrderSide.BUY, "x", target=1050.0)


def test_strict_mode_never_refuses_a_reduce_only_exit() -> None:
    sig = build_signal(
        INSTRUMENT, OrderSide.SELL, "exit", metadata={STOP_KEY: 990.0, "reduce_only": True}
    )
    req = DecisionPipeline(unconfigured_sizer()).build_request(
        sig, Price(Decimal("1000.0")), "ema_cross_long"
    )
    assert req is not None and req.stop_loss_price is None


def test_strict_mode_accepts_a_signal_with_no_levels() -> None:
    sig = build_signal(INSTRUMENT, OrderSide.BUY, "sma_cross")
    assert DecisionPipeline(unconfigured_sizer()).build_request(
        sig, Price(Decimal("1000.0")), "sma_cross"
    ) is not None
