"""CLI quote commands must read the bound runtime, not a fresh paper book (M8).

``main()`` boots one runtime and hands it to ``run_cli``, but
``cmd_positions``/``cmd_account``/``cmd_orders`` each built their own
``TradingSession.paper()`` — so every quote command showed an empty paper
book while the server held the real one. The pinned contracts here:

* the bound session's engine/broker is the data source, and a session the
  command did not create is never stopped afterwards;
* the positions table no longer prints ``Position.market_value`` (quantity ×
  avg price, i.e. cost basis) under a P&L header — unrealized P&L only.
"""

from __future__ import annotations

from types import SimpleNamespace


def test_cmd_orders_uses_bound_runtime(capsys) -> None:
    runtime = SimpleNamespace(
        session=SimpleNamespace(
            state=SimpleNamespace(value="READY"),
            engine=SimpleNamespace(all_orders=lambda: [_order("o-1", "RELIANCE")]),
        ),
    )
    from tradex_interfaces.cli import cmd_orders

    rc = cmd_orders(SimpleNamespace(), runtime=runtime)
    assert rc == 0
    out = capsys.readouterr().out
    assert "RELIANCE" in out and "o-1" in out


def test_cmd_account_uses_bound_runtime(capsys) -> None:
    stopped: list[str] = []
    runtime = SimpleNamespace(
        session=SimpleNamespace(
            broker=SimpleNamespace(
                get_account=lambda: SimpleNamespace(account_id="ACC-1", balance=99.5)
            ),
            stop=lambda: stopped.append("x"),
        ),
    )
    from tradex_interfaces.cli import cmd_account

    rc = cmd_account(SimpleNamespace(), runtime=runtime)
    assert rc == 0
    out = capsys.readouterr().out
    assert "ACC-1" in out
    assert stopped == []  # a bound session is not this command's to stop


def _order(oid: str, symbol: str) -> SimpleNamespace:
    return SimpleNamespace(
        order_id=SimpleNamespace(value=oid),
        instrument=SimpleNamespace(
            instrument_id=SimpleNamespace(exchange="NSE", underlying=symbol)
        ),
        side=SimpleNamespace(value="BUY"),
        status=SimpleNamespace(value="ACK"),
        quantity=SimpleNamespace(value="10"),
    )


def test_positions_table_has_no_fake_pnl_column(capsys) -> None:
    from tradex_interfaces.cli import cmd_positions

    runtime = SimpleNamespace(
        session=SimpleNamespace(
            state=SimpleNamespace(value="READY"),
            engine=SimpleNamespace(
                cache=SimpleNamespace(all_positions=lambda: [_position()])
            ),
            cache=SimpleNamespace(),
        ),
    )
    rc = cmd_positions(SimpleNamespace(), runtime=runtime)
    assert rc == 0
    out = capsys.readouterr().out
    # market_value (10 × 15000 = cost basis) must not be printed as P&L;
    # the honest unrealized P&L is printed instead.
    assert "150000.00" not in out
    assert "1250.00" in out


def _position() -> SimpleNamespace:
    """The fields ``cmd_positions`` prints, shaped like ``domain.Position``.

    ``market_value`` is the quantity × avg price figure the broken table
    printed under "P&L"; ``unrealized_pnl`` is the honest one.
    """
    return SimpleNamespace(
        instrument=SimpleNamespace(
            instrument_id=SimpleNamespace(exchange="NSE", underlying="RELIANCE")
        ),
        quantity=SimpleNamespace(value="10"),
        avg_price=SimpleNamespace(value="15000"),
        unrealized_pnl=SimpleNamespace(amount="1250.00"),
        market_value="150000.00",
    )


def test_positions_table_drops_pnl_when_the_object_has_none(capsys) -> None:
    from tradex_interfaces.cli import cmd_positions

    bare = _position()
    del bare.unrealized_pnl
    runtime = SimpleNamespace(
        session=SimpleNamespace(
            engine=SimpleNamespace(cache=SimpleNamespace(all_positions=lambda: [bare]))
        ),
    )
    rc = cmd_positions(SimpleNamespace(), runtime=runtime)
    assert rc == 0
    out = capsys.readouterr().out
    assert "RELIANCE" in out  # the row still prints
    assert "150000.00" not in out
