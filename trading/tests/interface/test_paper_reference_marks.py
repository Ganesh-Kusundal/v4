"""Served paper positions are marked from the broker's lake reference."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from fastapi.testclient import TestClient
from tradex_config.schema import AppConfig, RiskConfig
from tradex_domain import UNBOUNDED
from tradex_domain.instruments import Equity
from tradex_domain.market import Quote
from tradex_domain.value_objects import Price
from tradex_interfaces.fastapi_app import create_app
from tradex_runtime.session_impl import TradingSession

_INSTRUMENT = Equity.of("NSE", "RELIANCE")


def _config(runtime_dir: str) -> AppConfig:
    return AppConfig(
        mode="paper",
        runtime_dir=runtime_dir,
        risk=RiskConfig(
            max_order_value=Decimal("10000000"),
            max_position_value=Decimal("10000000"),
            max_orders_per_minute=1000,
            max_daily_loss_amt=UNBOUNDED,
            max_drawdown_pct=UNBOUNDED,
            allow_short=True,
        ),
    )


def test_paper_position_is_marked_at_the_reference_price(tmp_path) -> None:
    session = TradingSession.paper(config=_config(str(tmp_path)))
    try:
        session.engine.restore_cash(Decimal("10000000"), re_anchor=True)
        seed_at = datetime.now(UTC)
        reference = {"price": Decimal("1281.9"), "at": seed_at}
        session.broker.reference_price = lambda _inst: (
            reference["price"],
            reference["at"],
        )
        session.engine.cache.update_quote(
            Quote(
                instrument=_INSTRUMENT,
                ltp=Price(value=reference["price"]),
                timestamp=seed_at,
            )
        )

        client = TestClient(create_app(session=session))
        placed = client.post(
            "/api/orders",
            json={
                "exchange": "NSE",
                "symbol": "RELIANCE",
                "side": "BUY",
                "quantity": 2,
                "order_type": "LIMIT",
                "price": "1300",
            },
            headers={"Idempotency-Key": "paper-reference-mark-1"},
        )
        assert placed.status_code == 200, placed.text

        marked_at = seed_at + timedelta(seconds=30)
        reference["price"] = Decimal("1300")
        reference["at"] = marked_at
        response = client.get("/api/portfolio")
        assert response.status_code == 200, response.text
        (row,) = response.json()["positions"]
        assert row["quantity"] == 2
        assert row["avg_price"] == 1281.9
        assert row["mark_price"] == 1300
        assert row["ts"] == int(marked_at.timestamp() * 1000)
        assert row["mark_source"] == "LTP"
        assert row["market_value"] == 2600
        assert response.json()["mode"] == "paper"
        assert Decimal(str(row["unrealized_pnl"])) == Decimal("36.20")
    finally:
        session.stop()
