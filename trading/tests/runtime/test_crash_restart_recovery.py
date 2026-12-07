"""Inc7: crash/kill + restart recovery restores Inc2b reservations.

The plan's release gate asks for crash/restart recovery "including
Increment 2 reservation restore ... under kill". The suites around it
prove the pieces in-process (event-log replay in
``execution/tests/test_recovery.py``, cold-boot wiring in
``test_boot_cold_start_wiring.py``, epochs in
``runtime/tests/test_feed_recovery_epoch.py``), but none of them kills a
real process.

This test does. Phase A boots a real paper session in a subprocess with
a durable ``PersistenceConfig`` path, submits a LIMIT order against a
non-filling paper broker (``auto_fill=False`` — the order rests at ACK,
which is exactly the still-reserving state Inc2b counts), confirms the
reservation is visible, then blocks. The parent SIGKILLs the child: no
``session.stop()``, no atexit, no flush beyond what SQLite already
committed per append. Phase B boots a fresh subprocess against the same
persistence path and must report the ACK order recovered and the same
reserved exposure — reservation rebuilt from the recovered OMS snapshot
with no parallel durable state, as Inc2b designed it.

If phase B comes up with zero reserved exposure, the restart silently
forgot a working order and the Inc2b gate is dead after every crash.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys

import pytest

# The subprocess must import the workspace packages the same way the test
# process does. ``uv run pytest`` already put the venv's interpreter in
# charge; sys.executable is that interpreter, and the editable installs
# resolve regardless of cwd.
_CHILD_COMMON = """
import json
import sys
import time
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal

from tradex_brokers.paper import PaperBroker
from tradex_config.schema import AppConfig, ExecutionConfig, PersistenceConfig
from tradex_domain import (
    CorrelationId, Equity, OrderRequest, OrderSide, OrderType, Price,
    Quantity, TimeInForce,
)
from tradex_domain.market import Quote
from tradex_runtime.startup import boot
from trading.tests.risk_support import permissive_risk

DB_PATH = sys.argv[1]
INSTRUMENT = Equity.of("NSE", "RELIANCE")


def _config() -> AppConfig:
    cfg = AppConfig(
        mode="paper",
        persistence=PersistenceConfig(path=DB_PATH),
        # Book matching, not the slippage path: PaperFillSource fills every
        # order immediately, so no ACK state could ever be observed resting.
        # The book source leaves a non-crossing LIMIT open with no fill,
        # which is the still-reserving state Inc2b counts.
        execution=ExecutionConfig(fill_path="book_matching"),
        risk=permissive_risk(),
    )
    # A real gross cap, so a forgotten reservation reads differently from
    # a restored one in risk.check as well as in reserved_exposure().
    return replace(cfg, risk=replace(cfg.risk, max_gross_exposure=Decimal("1500")))


def _seed_far_quote(cache) -> None:
    # Market at 2500; the resting BUY limits at 100 and never crosses.
    cache.update_quote(Quote(
        instrument=INSTRUMENT,
        ltp=Price(value=Decimal("2500")),
        bid=Price(value=Decimal("2499")),
        ask=Price(value=Decimal("2501")),
        timestamp=datetime.now(UTC),
    ))


def _resting_order(cid: str) -> OrderRequest:
    return OrderRequest(
        instrument=INSTRUMENT,
        side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        quantity=Quantity(value=Decimal("10")),
        price=Price(value=Decimal("100")),
        time_in_force=TimeInForce.DAY,
        correlation_id=CorrelationId(value=cid),
    )
"""


@pytest.mark.skipif(os.name == "nt", reason="SIGKILL semantics are POSIX")
def test_kill_restart_restores_ack_reservation(tmp_path) -> None:
    db_path = tmp_path / "orders.db"
    env = dict(os.environ)

    # ---- Phase A: boot, submit the resting order, report, block. ----
    # NOTE: child snippets are flush-left on purpose. _CHILD_COMMON has
    # zero-indent lines, so textwrap.dedent on the concatenation would
    # leave the phase block indented and the child would die with an
    # IndentationError before printing anything.
    phase_a = _CHILD_COMMON + """\
session = boot(_config(), broker=PaperBroker(), wire_strategies=False)
try:
    _seed_far_quote(session.engine.cache)
    receipt = session.engine.submit(_resting_order("inc7-kill-order"))
    risk = session.engine._risk
    print(json.dumps({
        "phase": "A",
        "status": str(receipt.status),
        "reserved": str(risk.reserved_exposure()),
        "orders": len(session.engine.cache.all_orders()),
    }), flush=True)
    print("INC7_A_READY", flush=True)
    while True:
        time.sleep(0.05)
finally:
    pass  # SIGKILL: finally blocks never run; that is the point.
"""

    proc_a = subprocess.Popen(
        [sys.executable, "-c", phase_a, str(db_path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    try:
        ready_line = ""
        assert proc_a.stdout is not None
        for _ in range(200):
            line = proc_a.stdout.readline()
            if not line:
                break
            if "INC7_A_READY" in line:
                break
            ready_line = line
        else:
            proc_a.kill()
            pytest.fail(f"phase A never became ready; last line: {ready_line!r}")

        a_report = json.loads(ready_line)
        assert a_report["reserved"] == "1000", a_report
        assert a_report["orders"] >= 1, a_report

        proc_a.send_signal(signal.SIGKILL)
        proc_a.wait(timeout=30)
    finally:
        if proc_a.poll() is None:
            proc_a.kill()
            proc_a.wait(timeout=30)

    assert db_path.exists(), "phase A must have created the durable event store"

    # ---- Phase B: fresh process, same persistence path. ----
    phase_b = _CHILD_COMMON + """\
session = boot(_config(), broker=PaperBroker(), wire_strategies=False)
try:
    risk = session.engine._risk
    orders = session.engine.cache.all_orders()
    statuses = sorted(str(o.status) for o in orders)
    # A second order that only fits if the reservation was forgotten:
    # 10x100 resting + 10x100 new = 2000 > 1500 cap when restored.
    probe = _resting_order("inc7-probe")
    print(json.dumps({
        "phase": "B",
        "reserved": str(risk.reserved_exposure()),
        "orders": len(orders),
        "statuses": statuses,
        "probe_admitted": bool(risk.check(probe)),
    }), flush=True)
finally:
    session.stop()
"""

    proc_b = subprocess.run(
        [sys.executable, "-c", phase_b, str(db_path)],
        capture_output=True,
        text=True,
        timeout=120,
        env=env,
    )
    assert proc_b.returncode == 0, proc_b.stderr[-4000:]
    b_line = next(
        (ln for ln in proc_b.stdout.splitlines() if ln.startswith('{"phase": "B"')),
        "",
    )
    assert b_line, proc_b.stdout[-2000:]
    b_report = json.loads(b_line)

    # The Inc2b assertion: the working order and its reservation survived
    # a SIGKILL, rebuilt purely from the recovered OMS snapshot.
    assert b_report["orders"] >= 1, b_report
    assert any("ACK" in s for s in b_report["statuses"]), b_report
    assert b_report["reserved"] == "1000", b_report
    assert b_report["probe_admitted"] is False, b_report
