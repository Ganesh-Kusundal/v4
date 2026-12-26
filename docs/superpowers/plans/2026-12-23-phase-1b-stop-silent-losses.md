# Phase 1b, Stop the Silent Losses: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Order books keep flowing when another client leaves, and the gateway reports its own feed truthfully.

**Architecture:** The gateway's `FeedRegistry` records what each named client holds, and a leaving client releases only that. Every depth start and stop is logged, counted and pushed to clients. Health reads the feed that carries the market data, while the paper order gate stays where it is. The OrderFlowScalper rewrite names its streams, and its order-book stream resumes after a drop.

**Tech Stack:** Python 3.13, FastAPI, pytest (gateway); TypeScript, vitest (rewrite). No new dependencies.

**Spec:** `docs/architecture-review/2026-12-23-trading-platform-architecture-review.md`, section 14 phase 1b (line 848) and section 15.

## Decisions to check

1. **Prices are not resumed; only order books are.** The approved text says "The app sends a fixed stream id and resumes by sequence". The rewrite builds bars by the time a quote *arrives* (`src/shared/market/barBuilder.ts:265`), so quotes replayed after a drop would put old prices in the current bar. Prices get a named but fresh stream on each connection, which behaves as today. Order books never reach the bars.
2. **The id is fixed per app process, not forever.** With one constant id, two copies of the app would keep disconnecting each other.
3. **The 17 uncommitted live-feed files must be kept, not shelved.** Without them one quiet symbol degrades the whole feed. Once health is truthful (Task 4), that would block every entry in the rewrite.
4. **`/health/ready` will answer 503 whenever the data feed is silent, including overnight.** Nothing on this Mac polls it. The Docker image's health check does, but this deployment does not use Docker. The old scalper's `getHealth()` throws on a 503; its callers were not checked.
5. **The rewrite will pause entries while a depth socket reconnects**, because that still marks the whole feed as resynchronizing. Phase 3 separates the two.
6. **"Broker sockets" is measured as active broker streams (0 to 2).** Counting real sockets per account is phase 3.
7. **Task 1 brings forward "subscribing twice changes nothing" from phase 3**, for named clients only. The spec's own test needs it.

## Global Constraints

- Write a failing test first. One concern per commit. Run the package's existing tests before moving on.
- Wire changes only add fields. Task 6 also sends an existing frame type in one more situation.
- Run every v4 test through `suites.sh` (below). It tests a copy of the working tree without `.env*`. In the main checkout about 220 tests that start a session fail wherever `.env.local` is off limits, which hides real regressions. A git worktree would test the main checkout's code instead of its own.
- Do not hardcode broker instrument tokens. Do not swallow exceptions silently.
- Keep the 503 wording `feed not ready: <state>` exactly; the rewrite parses it.
- Do not add: socket counting per account, splitting depth at 50, or separate quote and depth readiness (all phase 3).
- Never push. End each commit message with `Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>`.
- Ask the user before every gateway or app restart, and restart only outside 09:15–15:30 IST.
- Never write to the rewrite's `.data/` folder.
- Rollback: revert this phase's commits and restart the gateway. For the rewrite, copy the saved files back.

## Review Focus

1. The data feed is down, or the market is closed, when the gateway starts: the gateway still starts and paper orders still work. (Task 4)
2. A client asks for depth at the moment the last depth holder leaves: depth keeps running. (Task 1)
3. A client's repeated request is refused: it keeps the instruments it already had. (Tasks 1 and 2)
4. The app drops an instrument while its order-book socket is down: the gateway releases it after the reconnect. (Task 7)
5. The price socket drops and returns: no old quote reaches the bars. (Task 7)

---

## Before Task 1

- [ ] **Check the tree.** Run `git status --short | grep '^ M'`. Expected: no output. If files are listed, stop: their author must commit them first (decision 3).
- [ ] **Check that no other session is editing this folder**, then run `git switch -c fix/phase-1b-silent-losses`.
- [ ] **Save the test runner** as `$TMPDIR/suites.sh`. With a second argument it runs only those files.

```bash
#!/bin/bash
# From the repo root:  bash suites.sh NAME ['test files']  ->  $TMPDIR/suites/NAME/failures.txt
set -uo pipefail
PY=$PWD/.venv/bin/python OUT=$TMPDIR/suites/$1 SHOW=1
mkdir -p "$OUT" && rm -f "$OUT"/*.log
git ls-files -co --exclude-standard | grep -vE '(^|/)\.env' |
  while read -r f; do [ -f "$f" ] && echo "$f"; done | tar -cf "$OUT/tree.tar" -T -
run() { # name, paths, part, parts. One copy each: live-boot tests lock runtime/live/dhan.writer.lock
  mkdir -p "$OUT/$1.tree" && cd "$OUT/$1.tree" && tar -xf ../tree.tar || exit 1
  PYTHONPATH=$(ls -d "$PWD"/*/src | paste -sd: -) "$PY" -m pytest \
    $(ls -d $2 | awk "NR%${4:-1}==${3:-0}") -q -p no:cacheprovider --tb=short -W ignore -rfE > "$OUT/$1.log" 2>&1
}
if [ $# -gt 1 ]; then
  SHOW=60; run files "$2" &
else
  run market market_data/tests &
  run interfaces interfaces/tests &
  run misc 'observability/tests config/tests tests/domain/test_constants.py' &
  for i in 0 1; do run runtime$i 'runtime/tests/test_*.py runtime/tests/*/test_*.py' $i 2 & done
  for i in 0 1 2 3; do run trading$i 'trading/tests/interface/test_*.py' $i 4 & done
fi
wait
rm -r "$OUT"/*.tree "$OUT/tree.tar"
grep -hE '^(FAILED|ERROR) ' "$OUT"/*.log | sed 's/ - .*//' | sort > "$OUT/failures.txt"
tail -qn$SHOW "$OUT"/*.log
```

- [ ] **Record the baseline.** Run `bash $TMPDIR/suites.sh baseline` (about 35 seconds, about 3,700 tests).

On 23 December the baseline had 57 failures, the same ones on every run: tests that need the internet, a local port or the real data lake, and 22 that also fail on the last commit (`7cba22e4`), several of them because the order gate is closed. Phase 1b does not fix them. "No new failures" below means that the `diff` prints nothing. Task 6 changes one existing test, `test_resume_from_seq_has_no_gap`; no other existing test should need more than an added field.

---

### Task 1: The registry knows who holds depth

**Files:**
- Modify: `market_data/src/tradex_market_data/feed/service.py:858` (`FeedRegistry`)
- Test: `runtime/tests/test_market_feed.py` (class `TestFeedRegistry`)

**Interfaces:**
- Produces: `FeedRegistry.subscribe(instruments, *, depth="off", client: str | None = None) -> None`
- Produces: `FeedRegistry.unsubscribe(instruments, *, client: str | None = None) -> None`

- [ ] **Step 1: Write the failing tests** (add `import threading` and `import time` if missing)

```python
def test_quote_client_leaving_keeps_another_clients_depth(self) -> None:
    reg, feed, _, _ = self._make_registry()
    reg.subscribe([_reliance()], depth="30", client="book")
    reg.subscribe([_reliance()], client="prices")
    reg.unsubscribe([_reliance()], client="prices")
    assert feed.depth_enabled is True
    assert feed.instruments == {_reliance().instrument_id}

def test_repeated_subscribe_needs_one_release(self) -> None:
    reg, feed, _, _ = self._make_registry()
    for _ in range(3):
        reg.subscribe([_reliance()], depth="30", client="a")
    reg.unsubscribe([_reliance()], client="a")
    assert reg.any_depth is False
    assert feed.depth_enabled is False
    assert feed.instruments == set()

def test_repeated_subscribe_restarts_a_stopped_feed(self) -> None:
    reg, feed, _, _ = self._make_registry()
    reg.subscribe([_reliance()], depth="30", client="a")
    feed.stop()
    reg.subscribe([_reliance()], depth="30", client="a")
    assert feed.depth_enabled is True

def test_client_switches_between_quote_and_depth(self) -> None:
    reg, feed, _, _ = self._make_registry()
    reg.subscribe([_reliance()], client="a")
    reg.subscribe([_reliance()], depth="30", client="a")
    assert feed.depth_enabled is True
    reg.subscribe([_reliance()], client="a")
    assert feed.depth_enabled is False
    assert feed.instruments == {_reliance().instrument_id}

def test_releasing_what_the_client_never_held_is_ignored(self) -> None:
    reg, feed, _, _ = self._make_registry()
    reg.subscribe([_reliance()], depth="30", client="a")
    reg.unsubscribe([_reliance()], client="b")
    assert feed.depth_enabled is True
    assert feed.instruments == {_reliance().instrument_id}

def test_failed_resubscribe_keeps_earlier_holdings(self, monkeypatch) -> None:
    reg, feed, _, _ = self._make_registry()
    reg.subscribe([_reliance()], client="a")
    real = feed.subscribe
    monkeypatch.setattr(feed, "subscribe", MagicMock(side_effect=RuntimeError("down")))
    with pytest.raises(RuntimeError):
        reg.subscribe([_reliance(), _tcs()], depth="30", client="a")
    monkeypatch.setattr(feed, "subscribe", real)
    assert reg.any_depth is False
    reg.unsubscribe([_reliance()], client="a")
    assert feed.instruments == set()

def test_joining_while_the_last_depth_client_leaves(self, monkeypatch) -> None:
    reg, feed, _, _ = self._make_registry()
    reg.subscribe([_reliance()], client="quotes")
    reg.subscribe([_reliance()], depth="30", client="old")
    stopping, proceed = threading.Event(), threading.Event()
    real_stop = feed.stop_depth

    def slow_stop(*args, **kwargs):
        stopping.set()
        assert proceed.wait(5)
        real_stop(*args, **kwargs)

    monkeypatch.setattr(feed, "stop_depth", slow_stop)
    leave = threading.Thread(target=reg.unsubscribe, args=([_reliance()],), kwargs={"client": "old"})
    join = threading.Thread(
        target=reg.subscribe, args=([_reliance()],), kwargs={"depth": "30", "client": "new"}
    )
    leave.start()
    assert stopping.wait(5)
    join.start()
    time.sleep(0.1)
    proceed.set()
    leave.join(5)
    join.join(5)
    assert feed.depth_enabled is True
```

- [ ] **Step 2: Run them.** `bash $TMPDIR/suites.sh new 'runtime/tests/test_market_feed.py'`. Expected: the seven new tests fail with `unexpected keyword argument 'client'`.

- [ ] **Step 3: Implement both methods**
  - Keep one map per client: `client → {instrument id → holds depth}`.
  - With `client`, only a new holding takes a reference. Quote to depth adds one depth reference, and depth to quote releases it (stop depth if it was the last).
  - `unsubscribe` with `client` releases a depth reference only if that client held depth, and skips ids it never held.
  - A repeated `subscribe` still calls `feed.subscribe` for every listed instrument. That call is idempotent, and it restarts a feed that was stopped in between.
  - A failed feed call restores the client's previous holdings, then raises.
  - Without `client`, behaviour does not change; existing tests pin it.
  - `unsubscribe` stops depth that nobody holds any more **before** it calls `feed.unsubscribe` for the dropped instruments. In the other order the feed stops itself first, and Task 3's log line could not name the client that left.
  - Make `_lock` a `threading.RLock` and hold it across the count change **and** the feed calls. The feed never calls the registry, so the lock order cannot reverse.

- [ ] **Step 4: Run the tests.** `bash $TMPDIR/suites.sh task1; diff $TMPDIR/suites/baseline/failures.txt $TMPDIR/suites/task1/failures.txt`. Expected: no new failures.

- [ ] **Step 5: Commit** `fix(feed): release only the depth a client holds`

Known limits, recorded for phase 3: when the last depth holder leaves an instrument that others hold for quotes, the broker keeps sending its book until depth stops altogether. If a request fails after its quotes were added, those quotes stay subscribed until a client asks for them again and leaves.

---

### Task 2: Streams use their name, and nothing fails quietly

**Files:**
- Modify: `interfaces/src/tradex_interfaces/routes/stream.py:526,734-775,815-840,1405-1412`
- Modify: `interfaces/src/tradex_interfaces/routes/stream_registry.py:202-213` (`evict`)
- Create: `interfaces/tests/test_stream_client_holdings.py`

**Interfaces:**
- Consumes: Task 1's `client=` argument. The value is always `self.stream.stream_id`.
- Produces: test helpers `_feed_app(grace: float = 30.0) -> tuple[FastAPI, MarketFeed]`, `_subscribe(ws, depth: str) -> dict` and `_next(ws, wanted: str) -> dict`, used by Tasks 3 and 5.

- [ ] **Step 1: Write the failing tests**

```python
from runtime.tests.test_market_feed import _FakeBroker, _make

def _feed_app(grace: float = 30.0):
    feed, _, bus = _make(_FakeBroker(has_depth_30=True))
    session = MagicMock()
    session.state, session.bus, session.mode, session.market_feed = "READY", bus, "paper", feed
    app = create_app(session=session)
    app.state.stream_detach_grace_seconds = grace
    return app, feed

def _subscribe(ws, depth: str) -> dict:
    ws.send_json({"type": "subscribe", "instruments": ["NSE:RELIANCE"], "depth": depth})
    return _read_until(ws, lambda f: f["type"] in ("subscribed", "error"))

def _next(ws, wanted: str) -> dict:
    """The next frame of this type, or the stats answer if none came first."""
    ws.send_json({"type": "stats"})
    return _read_until(ws, lambda f: f["type"] in (wanted, "stats"))

def test_depth_survives_a_quote_client_and_its_grace_period() -> None:
    app, feed = _feed_app(grace=0.05)
    with TestClient(app) as client, client.websocket_connect("/api/stream?stream=book") as book:
        _subscribe(book, "30")
        with client.websocket_connect("/api/stream?stream=prices") as prices:
            _subscribe(prices, "off")
        time.sleep(0.4)
        assert feed.depth_enabled is True

def test_refused_resubscribe_keeps_the_stream(monkeypatch) -> None:
    app, feed = _feed_app()
    with TestClient(app) as client, client.websocket_connect("/api/stream?stream=a") as ws:
        _subscribe(ws, "off")
        monkeypatch.setattr(feed, "subscribe", MagicMock(side_effect=RuntimeError("down")))
        assert _subscribe(ws, "30")["type"] == "error"
        _publish_quote(app.state.session.bus, "RELIANCE", "101")
        assert _next(ws, "quote").get("ltp") == "101"

def test_failed_release_is_logged(monkeypatch, caplog) -> None:
    app, _ = _feed_app(grace=0.05)
    with TestClient(app) as client:
        with client.websocket_connect("/api/stream?stream=a") as ws:
            _subscribe(ws, "off")
            monkeypatch.setattr(
                app.state.feed_registry, "unsubscribe", MagicMock(side_effect=RuntimeError("boom"))
            )
        time.sleep(0.4)
    assert "stream release failed client=a" in caplog.text
```

`_read_until` and `_publish_quote` are in `interfaces/tests/test_stream_registry_resume.py`; import them. `_next` is there because a read that waits for a frame that never comes would hang the test.

- [ ] **Step 2: Run them.** `bash $TMPDIR/suites.sh new 'interfaces/tests/test_stream_client_holdings.py'`. Expected: all three fail.

- [ ] **Step 3: Implement**
  - Pass `client=self.stream.stream_id` at the three registry calls (lines 748, 833 and in `_stream_teardown`).
  - `_subscribe`: remember the earlier `wanted` and `depth_mode` values, and restore them on failure instead of removing the ids.
  - `_stream_teardown`: replace the silent `pass` with `log.warning("stream release failed client=%s", …, exc_info=True)`. In `evict`, log `stream teardown failed client=%s` the same way.
  - Leave `_stream_teardown` synchronous. On a thread, a late release could undo a new subscribe by the same client.
  - Correct the comment at line 526: `release()` only counts connections.

- [ ] **Step 4: Run the tests.** `bash $TMPDIR/suites.sh task2; diff $TMPDIR/suites/baseline/failures.txt $TMPDIR/suites/task2/failures.txt`. Expected: no new failures.

- [ ] **Step 5: Commit** `fix(stream): name the client on every feed subscription`

---

### Task 3: Every depth start and stop is logged, counted and pushed

**Files:**
- Modify: `market_data/src/tradex_market_data/feed/service.py` (`__init__`, `unsubscribe`, `stop`, `stop_depth`, `_ensure_depth`, `_switch_broker`, `FeedRegistry`)
- Modify: `runtime/src/tradex_runtime/startup.py:213`, `interfaces/src/tradex_interfaces/_helpers.py` (`feed_status_payload`), `interfaces/src/tradex_interfaces/routes/stream.py:706-731`
- Modify: `docs/operations/metrics-catalog.md`
- Test: `runtime/tests/test_market_feed.py`, `interfaces/tests/test_stream_client_holdings.py`

**Interfaces:**
- Produces: `FeedService.__init__(..., metrics: Any | None = None)`
- Produces: `FeedService.stop_depth(self, reason: str = "requested") -> None`
- Produces: counter `feed_depth_transitions_total{action="started"|"stopped"}`
- Produces: `feed_status` field `depth_active: bool | None`

- [ ] **Step 1: Write the failing tests**

```python
# runtime/tests/test_market_feed.py
def test_depth_transitions_are_logged_and_counted(caplog) -> None:
    metrics = MetricsRegistry()
    feed = MarketFeed(broker=_FakeBroker(has_depth_30=True), bus=ReactiveBus(), metrics=metrics)
    reg = FeedRegistry(feed)
    with caplog.at_level("INFO"):
        reg.subscribe([_reliance()], depth="30", client="book")
        reg.unsubscribe([_reliance()], client="book")
    assert "depth started instruments=1" in caplog.text
    assert "depth stopped instruments=1 reason=last depth client left: book" in caplog.text
    assert metrics.get("feed_depth_transitions_total", action="started") == 1
    assert metrics.get("feed_depth_transitions_total", action="stopped") == 1

def test_stopping_the_feed_logs_the_depth_stop(caplog) -> None:
    feed, _, _ = _make(_FakeBroker(has_depth_30=True))
    feed.subscribe([_reliance()], depth="30")
    with caplog.at_level("INFO"):
        feed.stop()
    assert "depth stopped instruments=1 reason=feed stopped" in caplog.text

# interfaces/tests/test_stream_client_holdings.py
def test_clients_are_told_when_depth_stops(monkeypatch) -> None:
    monkeypatch.setattr(stream_module, "FEED_STATUS_POLL_SECONDS", 0.05)
    app, feed = _feed_app()
    with TestClient(app) as client, client.websocket_connect("/api/stream?stream=a") as ws:
        _subscribe(ws, "30")
        time.sleep(0.2)
        feed.stop_depth()
        time.sleep(0.2)
        frame = _next(ws, "feed_status")
        assert frame["type"] == "feed_status"
        assert frame["depth_active"] is False
```

- [ ] **Step 2: Run them.** `bash $TMPDIR/suites.sh new 'runtime/tests/test_market_feed.py interfaces/tests/test_stream_client_holdings.py'`. Expected: fail on `metrics`, on the missing log text, and on the missing frame.

- [ ] **Step 3: Implement**
  - One private method on `FeedService` writes the log line and raises the counter. Call it wherever `_depth_on` changes, in both directions.
  - Reasons: `feed stopped` in `stop()`, `broker switch` in `_switch_broker`, and `last depth client left: <client or "unnamed">` from the registry. Log at INFO. The client name goes in the log, not in a metric label.
  - When `unsubscribe` removes instruments from a running depth stream, log `depth released instruments=<n>`.
  - When `_ensure_depth` gets no subscription back, log a WARNING `depth did not start instruments=<n>`.
  - `depth_active` is `session.market_feed.depth_enabled` when that is a real `bool`, otherwise `None`. Add it to both return branches and to the watch `key`.
  - Pass `metrics=metrics` at `startup.py:213`, and add the counter to the catalogue as "Implemented".

- [ ] **Step 4: Run the tests.** `bash $TMPDIR/suites.sh task3; diff $TMPDIR/suites/baseline/failures.txt $TMPDIR/suites/task3/failures.txt`. Expected: no new failures. If a test compares the whole `feed_status` frame, add the new field to it.

- [ ] **Step 5: Commit** `feat(feed): report every depth start and stop`

---

### Task 4: Health reads the feed that carries the data

**Files:**
- Modify: `interfaces/src/tradex_interfaces/_helpers.py:75-156`, `interfaces/src/tradex_interfaces/fastapi_app.py:986,1243`
- Modify: `README.md:177-178`, `docs/operations/runbooks/stale-feed.md:18,58`, `docs/operations/runbooks/broker-disconnect.md:19`
- Test: `runtime/tests/test_paper_data_broker.py`

**Interfaces:**
- Produces: `can_bind(session: Any | None) -> bool` in `_helpers.py`. It is today's `is_ready` logic: session state plus order gate.
- Changes: `is_ready`, `readiness` and `feed_status_payload` read the data feed. Signatures stay the same.

- [ ] **Step 1: Write the failing test**

```python
def test_health_follows_the_data_feed_and_orders_stay_on_paper(tmp_path, monkeypatch) -> None:
    data = _data_broker()
    data._ws_backend = MagicMock()
    session = boot(_cfg(tmp_path), wire_strategies=False, data_brokers={"dhan": data})
    try:
        session.start_market_feed([Equity.of("NSE", "RELIANCE")])
        assert is_ready(session) is True
        assert feed_status_payload(session)["live_orders_enabled"] is True
        session.market_feed.supervisor.disconnected()
        assert is_ready(session) is False
        assert readiness(session).feed_ready is False
        status = feed_status_payload(session)
        assert status["ready"] is False
        assert status["live_orders_enabled"] is True
        assert can_bind(session) is True
        serve = MagicMock()
        monkeypatch.setattr("uvicorn.run", serve)
        start_fastapi_server(session)
        serve.assert_called_once()
    finally:
        session.stop()
```

- [ ] **Step 2: Run it.** `bash $TMPDIR/suites.sh new 'runtime/tests/test_paper_data_broker.py'`. Expected: import error for `can_bind`; with that stubbed, `is_ready` stays `True` after the disconnect. The last three lines guard the server start: they fail if `is_ready` changes and `start_fastapi_server` still calls it.

- [ ] **Step 3: Implement**
  - Use `session.market_feed.supervisor` only when `session.__dict__.get("_data_broker")` is set and that feed has a supervisor. Otherwise use `_feed_supervisor(session)` as today.
  - `live_orders_enabled` stays on the order gate: `_feed_supervisor` absent or ready, and `engine_ok`.
  - `start_fastapi_server` calls `can_bind` instead of `is_ready`. A silent data feed must not put the service in a restart loop. Its docstring and comment say it does the same check as `/health/ready`; correct both.
  - Keep `READY_STATE` and the word `supervisor` in the body of `is_ready`; `observability/tests/test_deploy_artifacts.py:502-514` checks for both.
  - Docs: `serve` starts when the session is ready, and `/health/ready` answers 503 while the data feed is silent, which includes closed-market hours.

- [ ] **Step 4: Run the tests.** `bash $TMPDIR/suites.sh task4; diff $TMPDIR/suites/baseline/failures.txt $TMPDIR/suites/task4/failures.txt`. Expected: no new failures.

- [ ] **Step 5: Commit** `fix(health): report the data broker's feed`

---

### Task 5: Client names in the log, and three gauges

**Files:**
- Modify: `interfaces/src/tradex_interfaces/routes/stream.py`, `interfaces/src/tradex_interfaces/routes/stream_registry.py`
- Modify: `market_data/src/tradex_market_data/feed/service.py`, `market_data/src/tradex_market_data/feed/monitor.py:328` (`_publish_metrics`)
- Modify: `docs/operations/metrics-catalog.md`
- Test: `interfaces/tests/test_stream_client_holdings.py`, `runtime/tests/test_market_feed.py`

**Interfaces:**
- Produces: `FeedService.depth_instrument_count -> int` (property)
- Produces: gauges `feed_broker_streams`, `feed_subscribed_instruments{channel="quote"|"depth"}`, `stream_clients`

- [ ] **Step 1: Write the failing tests**

```python
# interfaces/tests/test_stream_client_holdings.py
def test_log_names_the_client(caplog) -> None:
    app, _ = _feed_app(grace=0.05)
    app.state.session.metrics = metrics = MetricsRegistry()
    with caplog.at_level("INFO"), TestClient(app) as client:
        with client.websocket_connect("/api/stream?stream=orderflow-book") as ws:
            _subscribe(ws, "30")
            assert metrics.get("stream_clients") == 1
            ws.send_json({"type": "unsubscribe", "instruments": ["NSE:RELIANCE"]})
            _read_until(ws, lambda f: f["type"] == "unsubscribed")
        time.sleep(0.4)
    assert metrics.get("stream_clients") == 0
    for event in ("opened", "subscribed", "unsubscribed", "detached", "released"):
        assert f"stream {event} client=orderflow-book" in caplog.text

# runtime/tests/test_market_feed.py
def test_monitor_publishes_stream_gauges() -> None:
    metrics = MetricsRegistry()
    feed, _, _ = _make(_FakeBroker(has_depth_30=True))
    feed.subscribe([_reliance(), _tcs()])
    feed.subscribe([_reliance()], depth="30")
    FeedStaleMonitor(feed, metrics=metrics).poll_once()
    assert metrics.get("feed_broker_streams") == 2
    assert metrics.get("feed_subscribed_instruments", channel="quote") == 2
    assert metrics.get("feed_subscribed_instruments", channel="depth") == 1
```

- [ ] **Step 2: Run them.** `bash $TMPDIR/suites.sh new 'runtime/tests/test_market_feed.py interfaces/tests/test_stream_client_holdings.py'`. Expected: fail on the missing log text and the missing gauges.

- [ ] **Step 3: Implement**
  - Log at INFO: `opened` with `resumed=`, `superseded`, `subscribed` with `depth=`, the count and the first five ids, `unsubscribed` with the count, `detached`, and `released` on eviction. The ids are safe to log: `STREAM_ID_RE` already limits their characters. The log setup already adds the timestamp.
  - Set `stream_clients` after `acquire()` and `release()` from `registry.connection_count`, reading metrics with `getattr(self.session, "metrics", None)` as lines 264-272 do.
  - Set the other two gauges in `_publish_metrics` from `subscription_count`, `len(instruments)` and `depth_instrument_count`.
  - Add the three gauges to the catalogue. Say there that `feed_broker_streams` counts streams, not sockets.

- [ ] **Step 4: Run the tests.** `bash $TMPDIR/suites.sh task5; diff $TMPDIR/suites/baseline/failures.txt $TMPDIR/suites/task5/failures.txt`. Expected: no new failures.

- [ ] **Step 5: Commit twice:** `feat(stream): name the client in stream log lines`, then `feat(metrics): count streams, subscriptions and clients`

---

### Task 6: A resumed stream says so

The app needs to know where replayed frames end, or it would read an old answer as the answer to a new request.

**Files:**
- Modify: `interfaces/src/tradex_interfaces/routes/stream.py:355-358`
- Test: `interfaces/tests/test_stream_registry_resume.py:208-235`

**Interfaces:**
- Produces: after a successful replay the client receives `{"type": "stream_opened", "stream", "epoch", "resumed": true}`, following every replayed and leftover control frame. Quotes and books that were waiting while the client was away come after it.

- [ ] **Step 1: Change the existing test** `test_resume_from_seq_has_no_gap`. After the second connect, keep the line that publishes the TCS quote and add below it:

```python
opened = _read_until(ws, lambda f: f["type"] in ("stream_opened", "quote"))
assert opened["type"] == "stream_opened"
assert opened["resumed"] is True
assert opened["seq"] == last + 1
```

Then change the later assertion to `assert q2["seq"] == last + 2`.

- [ ] **Step 2: Run it.** `bash $TMPDIR/suites.sh new 'interfaces/tests/test_stream_registry_resume.py'`. Expected: this test fails, because the quote comes first.

- [ ] **Step 3: Implement.** In the `kind == "replay"` branch, also queue the frame with `self._control(...)`. The web UI already treats `resumed: true` as nothing to do.

- [ ] **Step 4: Run the tests.** `bash $TMPDIR/suites.sh task6; diff $TMPDIR/suites/baseline/failures.txt $TMPDIR/suites/task6/failures.txt`. Expected: no new failures.

- [ ] **Step 5: Commit** `feat(stream): confirm a resumed stream after the replay`

---

### Task 7: The rewrite names its streams and resumes order books

The gateway with Tasks 1 to 6 must be running before this task goes live. This folder has no git and is outside this session's write access, so ask for access first.

**Files:**
- Modify: `/Users/apple/Documents/OrderFlowScalper/src/backend/feed/GatewayStreamClient.ts`
- Modify: `/Users/apple/Documents/OrderFlowScalper/src/backend/composition/runtime.ts:137`
- Test: `/Users/apple/Documents/OrderFlowScalper/src/backend/feed/GatewayStreamClient.test.ts`
- `FeedNormalizer.ts` is in the spec's list but needs no change.

**Interfaces:**
- Produces: `GatewayStreamClientOptions.streamName?: string`. Without it, URLs and behaviour stay exactly as today.

- [ ] **Step 1: Save the three files** to `/Users/apple/Documents/OrderFlowScalper-before-1b/`, keeping their relative paths.

- [ ] **Step 2: Write the failing tests** in a new `describe('named streams')`, with fake timers. Shared setup: `makeClient({ wsFactory: factory, streamName: 'orderflow-3101' })`, `connect()`, `sockets[0].open()`, a depth subscription for `FUT_ID` at 20 levels, `sockets[1].open()`. `opened(resumed)` builds a `stream_opened` frame.

```ts
it('gives prices a fresh stream on every connection and never resumes them', () => {
  // receive a price frame with seq 7, drop the price socket, let it reconnect
  expect(first.url).toMatch(/\?stream=orderflow-3101-price-[0-9a-f]{8}-1$/);
  expect(second.url).toMatch(/\?stream=orderflow-3101-price-[0-9a-f]{8}-2$/);
  expect(second.url).not.toContain('from_seq');
});

it('resumes the order-book stream after the last frame it saw', () => {
  // receive a depth frame { stream: <book id>, seq: 41 }, drop, reconnect
  expect(firstBook.url).toMatch(/\?stream=orderflow-3101-book-[0-9a-f]{8}$/);
  expect(secondBook.url).toBe(`${firstBook.url}&from_seq=41`);
});

it('releases an instrument that was dropped while the book socket was down', () => {
  // hold FUT_ID and REL_ID, drop the book socket, unsubscribe REL_ID, reopen
  expect(secondBook.sent[0]).toEqual({ type: 'unsubscribe', instruments: [REL_ID] });
  expect(secondBook.sent.filter((m) => m.type === 'subscribe').flatMap((m) => m.instruments)).toEqual([FUT_ID]);
});

it('does not take a replayed answer as the answer to a new request', () => {
  // reopen, receive an old `subscribed`, then opened(true), then a refusal
  // after REFUSED_SUBSCRIBE_RETRY_MS:
  expect(secondBook.sent.filter((m) => m.type === 'subscribe')).toHaveLength(2);
});

it('logs why the gateway could not resume, without raising a gap', () => {
  // receive { type: 'resync_required', reason: 'buffer_evicted' }
  expect(records.some((r) => JSON.stringify(r).includes('buffer_evicted'))).toBe(true);
  expect(onGap).not.toHaveBeenCalled();
});
```

- [ ] **Step 3: Run them.** `npx vitest run src/backend/feed/GatewayStreamClient.test.ts`. Expected: the five new tests fail and the existing ones pass.

- [ ] **Step 4: Implement**
  - `createSocket(link)` adds the query. Leave `deriveV4StreamUrl` alone; its output is pinned by tests.
  - The token is `randomBytes(4).toString('hex')`, made once per client object.
  - The book link sets `lastSeq = envelope.seq` only when `envelope.stream` is its own id. Assign it, do not take the maximum: a new stream starts again at 1.
  - The book link keeps `held`, the ids asked for and not yet released, across drops. On open it sends one unsubscribe for the held ids no longer wanted, then the missing subscriptions.
  - Until `stream_opened` arrives on a connection, the named book link ignores `subscribed` and `error`. Everything wanted is asked for again on open, so a real refusal repeats.
  - `resync_required` goes to `warnThrottled` with its reason and dropped count. It must not call `onGap`, which would stop signals on that instrument for 25 minutes.
  - Update the comments above `sendSubscribe` and `sendUnsubscribe`; they describe the old gateway behaviour.
  - `runtime.ts` passes ``streamName: `orderflow-${env.PORT || 3100}` ``.

- [ ] **Step 5: Run the tests.** `npx vitest run src/backend/feed` and `npm run typecheck`. Expected: pass.

Known limits: the gateway keeps the newest 1,024 frames for a client that is away, so a longer drop loses older books. The last replayed book counts as fresh for up to 10 seconds, because depth frames carry no exchange time.

---

### Task 8: Prove it in one live session

**Files:**
- Create: `scripts/depth_presence.py`
- Test: `scripts/tests/test_depth_presence.py`
- Modify: `docs/architecture-review/2026-12-23-trading-platform-architecture-review.md` (phase 1b: measured result)

**Interfaces:**
- Produces: `presence(lines: Iterable[bytes], ids: Collection[str], day: date) -> dict[str, dict[int, float]]`: percent of the session at each book depth, per instrument.
- Produces: `python scripts/depth_presence.py TAPE.ndjson.gz --day YYYY-MM-DD ID [ID ...]`

- [ ] **Step 1: Write the failing test**

```python
DAY = date(2026, 12, 24)
OPEN = int(datetime(2026, 12, 24, 9, 15, tzinfo=IST).timestamp() * 1000)

def _tick(ms: int, levels: int) -> bytes:
    book = {"buy": [{"price": 1, "quantity": 1}] * levels, "sell": []}
    return json.dumps(
        {"k": "tick", "t": OPEN + ms, "tick": {"instrumentId": "X", "depth": book}},
        separators=(",", ":"),
    ).encode()

def test_time_is_credited_to_the_current_book_and_capped() -> None:
    lines = [_tick(-1000, 5), _tick(0, 20), _tick(3000, 1), _tick(4000, 20), _tick(60_000, 20)]
    # 3 s at 20 levels, 1 s at 1 level, then 56 s of silence capped at 10 s
    assert m.presence(lines, {"X"}, DAY)["X"] == pytest.approx({20: 1300 / 14, 1: 100 / 14})
```

- [ ] **Step 2: Run it, implement `presence`, run it again.** `bash $TMPDIR/suites.sh new 'scripts/tests/test_depth_presence.py'`. Count only 09:15 to 15:30 IST, cap each gap at 10 seconds, and accept a gzip file that ends early, because a live recording does.

- [ ] **Step 3: Check it against the review.** Run it on `/Users/apple/Documents/OrderFlowScalper/.data/recordings/2026-12-23_1798002710996.ndjson.gz` with `--day 2026-12-23 NFO:NIFTY:20261229:FUT`. Expected: about 50% at 20 levels, 26% at 1 and 24% at 5.

- [ ] **Step 4: Commit** `feat(scripts): measure how often the full order book is present`

- [ ] **Step 5: Restart the gateway, with the user's yes, outside market hours.** `launchctl kickstart -k gui/$(id -u)/com.tradex.backend`. Expected: `/health/live` answers 200. `/health/ready` may answer 503 until the market opens.

- [ ] **Step 6: Restart the rewrite on port 3101, with the user's yes.** Expected: the gateway log shows `stream opened client=orderflow-3101-book-…`.

- [ ] **Step 7: Run one full session in paper mode.** The TradeX web UI must show at least one of the five futures (NIFTY, BANKNIFTY, RELIANCE, TCS, HDFCBANK; front month). Reload it at least ten times, at least three minutes apart, so each old stream passes its 120-second grace period. That is what stopped depth on 23 December.

- [ ] **Step 8: Measure after the close**

| Check | How | Pass |
|---|---|---|
| Full book present | `depth_presence.py` on the day's recording, five futures. Read the percentage together with the credited time beside it | 99% or more at 20 levels or above, each (50% on 23 December). If the credited time is below 95% of the time the app was recording in the session, explain the gaps before calling it a pass |
| Every depth stop explained | Compare `feed_depth_transitions_total{action="stopped"}` from `/metrics` with the count of `depth stopped` log lines since the last gateway start (the log is kept across restarts, the counter is not) | Equal, each with a reason |
| No client lost an instrument | `feed_subscribed_instruments{channel="quote"}` against about 80 on 23 December; then check that each instrument the apps show still ticks | Any drop is explained by a `released` or `unsubscribed` line |
| REST load did not grow | Share of `/api` requests that are quotes or depth, from the access log | Not above 80% |

The third row covers the review's risk that some client relied on the leaked subscriptions. The gauge does not exist before this phase, so the earlier figure is the review's own count.

- [ ] **Step 9: Write the measured numbers into the review document** under phase 1b, including any row that failed, and commit `docs(review): record the phase 1b live result`.
