# TradeX Complete Build Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn the v4 backend, the MCP tool server and the TradeX Cockpit into one working product: a read-only NSE research desk where a user chats, runs backtests against the real datalake, and inspects runs, charts and reports — with every number traceable to a tool call.

**Architecture:** The agent runtime moves into `tradex_interfaces` (FastAPI, already has auth, CSRF, origin policy, `/metrics` and a deploy story) and streams turns over SSE. The MCP stdio server remains as a second adapter over the same tool functions, for Claude Desktop and other MCP clients. The Cockpit becomes a pure UI behind a same-origin Next BFF proxy, with no Python child process, no local tool schemas and no polling. Session/message/tool-call/run state lives in v4 SQLite; the Cockpit's Drizzle database is retired.

**Tech Stack:** Python 3.12 (FastAPI, uvicorn, sqlite3, pytest; provider SDKs via the optional `agent` extra), Next 16 / React 19 / TypeScript / Tailwind 4 / vitest (pnpm), `lightweight-charts` (already a dependency, currently unused). Task 9 removes `ai`, `@ai-sdk/*`, `@modelcontextprotocol/sdk`, `better-sqlite3` and `drizzle-*` from the Cockpit: the model client moves to Python with the loop, and MCP moves to the server side where it belongs.

**Spec:** `docs/superpowers/specs/2026-11-24-tradex-cockpit-greenfield-design.md` (read-only boundary, allowlist, local-first). This plan **deviates from that spec on one point** — the cockpit no longer speaks MCP stdio; see Decision 1. The spec's section "Transport" is superseded; its safety sections stand unchanged.

## Global Constraints

- **Read-only.** No order, cancel, modify or live tool may appear in `TOOL_DISPATCH`, `TOOL_SPECS`, or the Cockpit's tool list. `is_order_capable_name()` stays the final gate and must be a real check, never `assert` (it disappears under `python -O`).
- **MCP protocol version** answered by `initialize` is `2024-11-05`. Unknown methods return JSON-RPC error `-32601`; malformed envelopes return `-32600`.
- **Timestamps** in the datalake are IST, tz-naive. The tool layer converts to ISO strings at the boundary only; never store UTC.
- **Market windows** are inclusive: `start` and `end` are both inside the window. A date-only `end` means that day's 15:29 close, not midnight.
- **Every tool result** carries `source` and `as_of`; `as_of` is the last bar actually returned, and is absent when no bars were returned.
- **No new heavy dependencies** in v4: `openai` and `anthropic` go in `interfaces/pyproject.toml` under `[project.optional-dependencies] agent`, never in core `dependencies`.
- **Cockpit** commands are `pnpm test:run` and `pnpm build`; both must pass at every commit. v4 commands are `.venv/bin/python -m pytest <path> -q`.
- **One backend.** After Task 9 the Cockpit owns no persistence and no LLM client. `tradex-cockpit/lib/db/` and `lib/agent/runner.ts` are deleted.
- Naming is fixed across both halves: `interval` (not `timeframe`), `bars` (not `candles`), `strategy` (not `strategy_id`), `num_round_trips` (distinct from `num_trades`).

## Review Focus

1. **A rejected tool call must never render as "no data".** A validation error, a timeout and a genuinely empty window are three different outcomes and the user must be able to tell them apart.
2. **A window the lake has not got yet must say so.** The answer names the lake's real last bar rather than reporting an empty series. (The lake today ends 2026-11-06; on 2026-11-24 every "last 5 days" prompt hits this.)
3. **A one-year 1-minute history request must not blow up the server, the database or the DOM.** It is capped, truncated explicitly, and the truncation is visible in the response.
4. **A dropped SSE connection mid-turn resumes without duplicating or losing a message**, using the event id, not the wall clock.
5. **A malformed, oversized or empty chat body is refused with a 4xx** and costs no model tokens.

---

## Decisions

**Decision 1 — the agent runtime lives in v4, not in the Cockpit.** The Cockpit currently spawns `python -m tradex_interfaces.agent` per process, hand-copies the tool schemas, and polls SQLite every two seconds. Measured consequences: argument-name drift broke every `market_history` call and every `backtest`; a mocked MCP server in the test suite hid it; HMR orphans Python children. v4 already has the auth, CSRF, origin, `/metrics` and container story the agent needs. Cost: the Cockpit's `lib/agent/` and `lib/db/` are deleted and its chat goes over HTTP.

**Decision 2 — MCP stays, as an adapter, not the transport.** `tradex-agent` keeps working for Claude Desktop; both it and the HTTP loop call the same `TOOL_DISPATCH`, and both advertise `TOOL_SPECS`. One schema, two transports.

**Decision 3 — storage is server-side.** Sessions, messages, tool calls, runs and the event log live in one SQLite file under `runtime/`, mirroring the Cockpit's current schema. Chat history survives a browser refresh, is shared with MCP clients, and the Cockpit's Drizzle layer goes away.

**Decision 4 — the Cockpit keeps a same-origin BFF proxy.** `app/api/agent/[...path]/route.ts` forwards to v4 with the API key held server-side and passes SSE through. This avoids cross-origin cookies and `SameSite` surgery, and keeps the key out of the browser.

### What we take from `vibe-trading/`, and what we do not

| Pattern | Reference | What we build |
|---|---|---|
| Event-driven turns over SSE with `Last-Event-ID` resume | `agent/src/api/sessions_routes.py`, `agent/src/session/events.py`, `frontend/src/hooks/useSSE.ts` | `agent/events.py` + `routes/agent.py` + `useAgentStream` |
| Session store and checkpointing | `agent/src/session/store.py`, `checkpoint.py` | `agent/store.py` (SQLite, event log) |
| Tool call lifecycle + progress events | `agent/src/agent/tool_lifecycle.py`, `tool_progress.py` | `ToolCallStarted` / `ToolCallFinished` events with duration |
| Backtest run as a first-class object with detail view | `agent/src/api/runs_routes.py`, `frontend/src/pages/RunDetail.tsx` | `/api/agent/runs/{id}` + `/runs/[id]` page |
| Context budget / compaction / usage accounting | `agent/src/agent/context_budget.py`, `context_compact.py`, `llm_usage.py` | Token budget on `market_history`, usage event per turn |
| Grounding evals | `agent/evals/grounding/*` | `interfaces/tests/agent_evals/` |
| Multi-step tool loop with a step ceiling | `agent/src/agent/loop_streaming.py` | `agent/loop.py`, `MAX_STEPS = 6` |
| 28 data sources, alpha zoo, options lab, swarm, pixel office, 19 brokers, i18n | — | **Not ported.** TradeX is NSE execution and honest backtests; vibe-trading is multi-market research. Porting any of those would import its whole data layer. |

---

## Phase 0 — Make the seam truthful

### Task 1: MCP envelope hardening

**Size:** S
**Files:**
- Modify: `interfaces/src/tradex_interfaces/agent/server.py`
- Modify: `interfaces/src/tradex_interfaces/agent/schemas.py` (none expected; only if `tool_specs` grows)
- Test: `interfaces/tests/test_agent_server.py`

**Interfaces:**
- Produces: `handle_request(request: dict[str, Any]) -> dict[str, Any]` now tolerates any `params`; `serve()` never raises on a malformed line.
- Produces: error shapes `{"error": {"code": -32600, "message": "invalid request"}}` and `{"result": {}}` for `ping`.

- [ ] **Step 1: Write the failing tests**

```python
@pytest.mark.parametrize("payload", ["null", "[]", '"hi"', "5"])
def test_a_valid_json_non_object_does_not_end_the_loop(payload):
    stdout = io.StringIO()
    ping = json.dumps({"jsonrpc": "2.0", "id": 9, "method": "ping"})
    serve(io.StringIO(payload + "\n" + ping + "\n"), stdout)
    replies = [json.loads(line) for line in stdout.getvalue().splitlines()]
    assert replies[-1] == {"jsonrpc": "2.0", "id": 9, "result": {}}

def test_non_object_params_is_a_validation_error_not_a_crash():
    body = handle_request({"id": 1, "method": "tools/call", "params": [1]})
    assert body["result"]["isError"] is True

def test_ping_is_answered():
    assert handle_request({"id": 1, "method": "ping"})["result"] == {}
```

- [ ] **Step 2: Run to verify failure**

Run: `.venv/bin/python -m pytest interfaces/tests/test_agent_server.py -q`
Expected: FAIL — `AttributeError: 'NoneType' object has no attribute 'get'`; `ping` returns `-32601`.

- [ ] **Step 3: Implement**

In `server.py`: add `_envelope(raw: str) -> dict[str, Any] | None` returning `None` unless the parsed value is a `dict` with a string `method`; have `serve()` `continue` on `None` instead of indexing. In `handle_request`, normalise `params` with `params if isinstance(params, dict) else {}` before `.get`. Add the `ping` branch. Replace both module-level `assert` guards with an `if ... raise RuntimeError(...)` executed at import.

- [ ] **Step 4: Verify**

Run: `.venv/bin/python -m pytest interfaces/tests/test_agent_server.py -q` → PASS.
Run: `.venv/bin/python -O -m pytest interfaces/tests/test_agent_server.py -q` → PASS (the guard still fires, because it is no longer an `assert`).

- [ ] **Step 5: Commit**

```bash
git add interfaces/src/tradex_interfaces/agent/server.py interfaces/tests/test_agent_server.py
git commit -m "fix(agent): survive malformed MCP envelopes and answer ping"
```

### Task 2: Errors are not empty results; bars are capped; round trips are named

**Size:** M
**Files:**
- Modify: `interfaces/src/tradex_interfaces/agent/tools.py` (`result_to_dict`, `run_backtest`, `market_history`)
- Modify: `interfaces/src/tradex_interfaces/agent/schemas.py` (`_MARKET_HISTORY_ALLOWED_KEYS`, `TOOL_SPECS`)
- Test: `interfaces/tests/test_agent_tools.py`

**Interfaces:**
- Produces: `market_history(..., limit: int = 2000)` returning `{"bars": [...], "count": int, "total": int, "truncated": bool, "as_of": str | None, "source": str}`.
- Produces: `run_backtest(...)` output with `metrics.num_round_trips: int | None` and `trades: list[dict]` (each `{side, quantity, entry_price, exit_price, entry_time, exit_time, pnl}`), computed via `round_trips_from_fills(result.fills, bars=candles)`; `None` when the pairing is ambiguous (multi-symbol).
- Produces: `TOOL_SPECS.backtest.inputSchema.properties.limit` absent; `TOOL_SPECS.market_history.inputSchema.properties.limit` present with `default: 2000, maximum: 5000`. `config` added to the backtest schema.

- [ ] **Step 1: Write the failing tests**

```python
def test_market_history_reports_truncation_instead_of_silently_cutting():
    out = market_history(symbol="RELIANCE", interval="1m", start="2026-10-01", end="2026-10-03", limit=100)
    assert out["count"] == 100
    assert out["truncated"] is True and out["total"] > 100
    # as_of is the last bar RETURNED, not the last one available
    assert out["as_of"] == out["bars"][-1]["timestamp"]

def test_a_single_symbol_backtest_names_round_trips_separately_from_fills():
    out = run_backtest(_pairing_strategy(), _buy_sell_candles())
    assert out["metrics"]["num_trades"] == 2
    assert out["metrics"]["num_round_trips"] == 1
    assert len(out["trades"]) == 1

def test_specs_advertise_every_key_the_validator_accepts():
    props = _backtest_spec()["inputSchema"]["properties"]
    assert set(props) == set(_BACKTEST_ALLOWED_KEYS) - {"correlation_id"}
```

- [ ] **Step 2: Run to verify failure**

Run: `.venv/bin/python -m pytest interfaces/tests/test_agent_tools.py -q`
Expected: FAIL — `TypeError: market_history() got an unexpected keyword argument 'limit'`; `KeyError: 'num_round_trips'`.

- [ ] **Step 3: Implement**

Load the window once, slice `bars[:limit]`, keep `total = len(bars)`, and set `as_of` from `bars[min(limit, total) - 1]`. In `run_backtest`, pair fills with `round_trips_from_fills(result.fills, bars=candles)` inside `try/except ValidationReportError` and pass `num_round_trips` + `trades` into `result_to_dict`. Add `limit`, `config` to `TOOL_SPECS`. Import `round_trips_from_fills` and `ValidationReportError` from `tradex_analytics`.

- [ ] **Step 4: Verify**

Run: `.venv/bin/python -m pytest interfaces/tests/test_agent_tools.py -q` → PASS.

- [ ] **Step 5: Commit**

```bash
git add interfaces/src/tradex_interfaces/agent/tools.py interfaces/src/tradex_interfaces/agent/schemas.py interfaces/tests/test_agent_tools.py
git commit -m "fix(agent): cap history bars and report round trips beside fills"
```

### Task 3: Window semantics — inclusive end, refused inverted ranges, honest `as_of`

**Size:** S
**Files:**
- Modify: `interfaces/src/tradex_interfaces/agent/schemas.py` (`validate_iso_date`, `validate_market_history_args`, `validate_backtest_args`)
- Modify: `interfaces/src/tradex_interfaces/agent/tools.py` (`run_backtest` `as_of`)
- Test: `interfaces/tests/test_agent_schemas.py`

**Interfaces:**
- Produces: `validate_iso_date(value, *, field) -> datetime` (was `str`); date-only input becomes that day's start for `start` and `23:59:59.999999` for `end`.
- Produces: `validate_window(start: datetime, end: datetime) -> None` raising `ValueError("invalid window: start is after end")`.
- Consumes: `ParquetStorage.read` masking `ts <= hi`, which is why the end must be end-of-day.

- [ ] **Step 1: Write the failing tests**

```python
def test_a_date_only_end_includes_that_sessions_last_bar():
    w = validate_market_history_args({"symbol": "RELIANCE", "start": "2026-10-01", "end": "2026-10-01"})
    assert w["end"] == datetime(2026, 10, 1, 23, 59, 59, 999999)

def test_an_inverted_window_is_refused():
    with pytest.raises(ValueError, match="start is after end"):
        validate_market_history_args({"symbol": "RELIANCE", "start": "2026-10-10", "end": "2026-10-01"})
```

- [ ] **Step 2: Run to verify failure**

Run: `.venv/bin/python -m pytest interfaces/tests/test_agent_schemas.py -q`
Expected: FAIL — end is midnight; inverted window returns an empty result instead of raising.

- [ ] **Step 3: Implement**

Parse to `datetime` in `validate_iso_date`; widen a midnight `end` to end-of-day by testing whether the raw value had no time component. Call `validate_window` from both argument validators and from `market_history`/`backtest` before loading. Thread `datetime` through to `MarketWindowLoader().load(...)` — it already accepts datetimes.

- [ ] **Step 4: Verify**

Run: `.venv/bin/python -m pytest interfaces/tests/test_agent_schemas.py interfaces/tests/test_agent_tools.py -q` → PASS.

- [ ] **Step 5: Commit**

```bash
git add interfaces/src/tradex_interfaces/agent/schemas.py interfaces/src/tradex_interfaces/agent/tools.py interfaces/tests/test_agent_schemas.py
git commit -m "fix(agent): make market windows inclusive and refuse inverted ranges"
```

---

## Phase 1 — Agent runtime in v4

### Task 4: The event protocol

**Size:** S
**Files:**
- Create: `interfaces/src/tradex_interfaces/agent/events.py`
- Test: `interfaces/tests/agent/test_events.py`

**Interfaces:**
- Produces: `Event` base with `id: int`, `kind: str`, `to_sse() -> str` emitting `id: <n>\nevent: <kind>\ndata: <json>\n\n`.
- Produces: `SessionCreated(session_id)`, `MessageDelta(text)`, `ToolCallStarted(call_id, tool, args)`, `ToolCallFinished(call_id, tool, status, duration_ms, error)`, `RunSaved(run_id)`, `Usage(input_tokens, output_tokens)`, `TurnDone(text)`, `TurnError(message)`.
- Produces: `parse_sse_block(block: str) -> dict` used by tests and by replay.

- [ ] **Step 1: Write the failing test**

```python
def test_events_serialise_to_sse_with_monotonic_ids():
    seq = Sequence()
    a = seq.emit(MessageDelta("hi"))
    b = seq.emit(TurnDone("hi"))
    assert a.id == 1 and b.id == 2
    assert a.to_sse().startswith("id: 1\nevent: message.delta\ndata: ")
    assert parse_sse_block(b.to_sse())["data"] == {"text": "hi"}
```

- [ ] **Step 2: Run to verify failure**

Run: `.venv/bin/python -m pytest interfaces/tests/agent/test_events.py -q` → FAIL, module does not exist.

- [ ] **Step 3: Implement**

Dataclasses, one `EVENT_KIND` class attribute each (`message.delta`, `tool.started`, `tool.finished`, `run.saved`, `turn.done`, `turn.error`, `session.created`, `usage`). `json.dumps(data, separators=(",", ":"))`. `Sequence` is a tiny counter object; ids come from the store in production, from `Sequence` in tests.

- [ ] **Step 4: Verify**

Run: `.venv/bin/python -m pytest interfaces/tests/agent/test_events.py -q` → PASS.

- [ ] **Step 5: Commit**

```bash
git add interfaces/src/tradex_interfaces/agent/events.py interfaces/tests/agent/test_events.py
git commit -m "feat(agent): add the SSE event protocol"
```

### Task 5: Session store with replayable event log

**Size:** M
**Files:**
- Create: `interfaces/src/tradex_interfaces/agent/store.py`
- Test: `interfaces/tests/agent/test_store.py`

**Interfaces:**
- Consumes: `Event` from Task 4.
- Produces: `AgentStore(path: Path)` with `create_session(title) -> str`, `list_sessions() -> list[dict]`, `append_message(session_id, role, content) -> str`, `list_messages(session_id) -> list[dict]`, `start_tool_call(session_id, tool, args) -> str`, `finish_tool_call(call_id, status, result=None, error=None)`, `list_tool_calls(session_id) -> list[dict]`, `save_run(session_id, call_id, args, result) -> str`, `get_run(run_id) -> dict | None`, `list_runs(session_id) -> list[dict]`, `append_event(session_id, event) -> int`, `events_after(session_id, after_id) -> list[Event]`, `close()`.
- Produces: table names `agent_sessions`, `agent_messages`, `agent_tool_calls`, `agent_runs`, `agent_events`. `agent_events(id INTEGER PRIMARY KEY AUTOINCREMENT, session_id, kind, data_json)`.
- Default path: `runtime/agent_sessions.db` via the same anchor `runtime/` already uses; `TRADEX_AGENT_DB` overrides.

- [ ] **Step 1: Write the failing tests**

```python
def test_events_replay_strictly_after_the_given_id(tmp_path):
    s = AgentStore(tmp_path / "a.db")
    sid = s.create_session("t")
    a = s.append_event(sid, MessageDelta("one"))
    b = s.append_event(sid, MessageDelta("two"))
    assert [e.id for e in s.events_after(sid, after_id=a)] == [b]
    assert [e.id for e in s.events_after(sid, after_id=None)] == [a, b]

def test_a_tool_call_records_its_duration(tmp_path):
    s = AgentStore(tmp_path / "a.db")
    sid = s.create_session("t")
    cid = s.start_tool_call(sid, "backtest", {"symbol": "RELIANCE"})
    s.finish_tool_call(cid, "ok", result={"metrics": {}})
    call = s.list_tool_calls(sid)[0]
    assert call["status"] == "ok" and call["duration_ms"] >= 0
```

- [ ] **Step 2: Run to verify failure**

Run: `.venv/bin/python -m pytest interfaces/tests/agent/test_store.py -q` → FAIL, module does not exist.

- [ ] **Step 3: Implement**

`sqlite3.connect(path, check_same_thread=False)`, `row_factory = sqlite3.Row`, `PRAGMA journal_mode=WAL`, `PRAGMA foreign_keys=ON`, schema created on open with `CREATE TABLE IF NOT EXISTS`. Store ISO-8601 UTC for `created_at` (storage timestamps are operational metadata, not market data) and never put them in a candle.

- [ ] **Step 4: Verify**

Run: `.venv/bin/python -m pytest interfaces/tests/agent/test_store.py -q` → PASS.

- [ ] **Step 5: Commit**

```bash
git add interfaces/src/tradex_interfaces/agent/store.py interfaces/tests/agent/test_store.py
git commit -m "feat(agent): persist sessions, tool calls, runs and a replayable event log"
```

### Task 6: Real tool-calling models, and no silent echo

**Size:** M
**Files:**
- Modify: `interfaces/src/tradex_interfaces/agent/llm.py`
- Modify: `interfaces/src/tradex_interfaces/agent/llm_openai.py`, `llm_anthropic.py`
- Modify: `interfaces/pyproject.toml` (`[project.optional-dependencies] agent = ["openai>=1,<3", "anthropic>=0.40,<1"]`)
- Test: `interfaces/tests/test_agent_llm.py`

**Interfaces:**
- Produces: `ChatMessage(role, content, tool_calls: list[ToolCall] = [])`; `ToolCall(name, arguments, id)`.
- Produces: `ChatModel.complete(messages, tools) -> ChatMessage` where `tools` is `TOOL_SPECS` and a returned `tool_calls` non-empty means "run these".
- Produces: `get_chat_model(provider: str | None = None) -> ChatModel`, raising `AgentConfigError(f"provider {provider!r} is not configured")` when the SDK is missing or the key is absent. `EchoChatModel` is returned **only** for `provider in ("", "echo")`.
- Env: `TRADEX_AGENT_PROVIDER` ∈ {`echo`, `openai`, `anthropic`, `openrouter`}; `TRADEX_AGENT_MODEL`; `OPENROUTER_BASE_URL` default `https://openrouter.ai/api/v1`.

- [ ] **Step 1: Write the failing tests**

```python
def test_a_configured_provider_without_a_key_raises_instead_of_echoing(monkeypatch):
    monkeypatch.setenv("TRADEX_AGENT_PROVIDER", "anthropic")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(AgentConfigError, match="not configured"):
        get_chat_model()

def test_echo_must_be_asked_for_by_name(monkeypatch):
    monkeypatch.setenv("TRADEX_AGENT_PROVIDER", "echo")
    assert isinstance(get_chat_model(), EchoChatModel)

def test_the_tools_argument_reaches_the_provider(monkeypatch):
    seen = {}
    monkeypatch.setattr("tradex_interfaces.agent.llm._openai_complete", lambda m, t, **kw: seen.update(tools=t))
    get_chat_model("openai").complete([ChatMessage("user", "hi")], TOOL_SPECS)
    assert seen["tools"] == TOOL_SPECS
```

- [ ] **Step 2: Run to verify failure**

Run: `.venv/bin/python -m pytest interfaces/tests/test_agent_llm.py -q`
Expected: FAIL — the current fallback returns `EchoChatModel`; `AgentConfigError` does not exist.

- [ ] **Step 3: Implement**

`llm.py` holds the protocol, `AgentConfigError`, `EchoChatModel` and provider selection only. Each adapter maps `TOOL_SPECS` to its native tool schema and parses `tool_calls` out of the response; `complete()` is synchronous and adapter-internal (streaming is a later concern — the loop emits `MessageDelta` per completed step, which the UI renders as it arrives). Delete the bare `except Exception: pass`.

- [ ] **Step 4: Verify**

Run: `.venv/bin/python -m pytest interfaces/tests/test_agent_llm.py -q` → PASS.

- [ ] **Step 5: Commit**

```bash
git add interfaces/src/tradex_interfaces/agent/llm.py interfaces/src/tradex_interfaces/agent/llm_openai.py interfaces/src/tradex_interfaces/agent/llm_anthropic.py interfaces/pyproject.toml interfaces/tests/test_agent_llm.py
git commit -m "feat(agent): make providers real and stop echoing prompts as answers"
```

### Task 7: The loop

**Size:** M
**Files:**
- Create: `interfaces/src/tradex_interfaces/agent/loop.py`, `interfaces/src/tradex_interfaces/agent/prompt.py`
- Test: `interfaces/tests/agent/test_loop.py`, `interfaces/tests/agent/conftest.py` (`ScriptedModel`)

**Interfaces:**
- Consumes: `AgentStore` (Task 5), `Event` (Task 4), `get_chat_model` (Task 6), `TOOL_DISPATCH` (Task 1).
- Produces: `SYSTEM_PROMPT: str` in `agent/prompt.py` — the read-only copilot instructions, carrying the fill-vs-round-trip rule and the "call `data_coverage` before reporting an empty window" rule.
- Produces: `ScriptedModel(tool_calls: list[ToolCall], text: str)` and `AlwaysToolModel(call: ToolCall)` in `tests/agent/conftest.py`. `ScriptedModel` returns the scripted calls on its first `complete()` and the text afterwards; `AlwaysToolModel` returns the same call every time, which is what makes the step ceiling testable.
- Produces: `run_turn(*, store, session_id, user_text, model, emit: Callable[[Event], None], max_steps: int = 6) -> None`.
- Emits, per turn: `message.delta` per assistant text block, `tool.started`/`tool.finished` per call, `run.saved` for a `backtest`, `usage` once, `turn.done` last, `turn.error` instead of `turn.done` on failure.
- Produces: `MAX_STEPS = 6`; exceeding it emits `turn.error("step limit reached")` and still writes an assistant message saying so.

- [ ] **Step 1: Write the failing tests**

```python
def test_tool_calls_are_persisted_and_emitted_in_order(tmp_path):
    store = AgentStore(tmp_path / "a.db")
    sid = store.create_session("t")
    events = []
    run_turn(store=store, session_id=sid, user_text="list them",
             model=ScriptedModel([ToolCall("list_strategies", {})], "here they are"),
             emit=events.append)
    kinds = [e.kind for e in events]
    assert kinds == ["tool.started", "tool.finished", "message.delta", "turn.done"]
    assert store.list_tool_calls(sid)[0]["tool_name"] == "list_strategies"

def test_a_failing_tool_is_reported_and_the_turn_continues(tmp_path):
    store = AgentStore(tmp_path / "a.db")
    sid = store.create_session("t")
    events = []
    run_turn(store=store, session_id=sid, user_text="run it",
             model=ScriptedModel([ToolCall("backtest", {"strategy": "nope", "symbol": "X"})],
                                 "that strategy does not exist"),
             emit=events.append)
    finished = next(e for e in events if e.kind == "tool.finished")
    assert finished.status == "error" and "nope" in finished.error
    assert events[-1].kind == "turn.done"

def test_the_step_limit_is_enforced(tmp_path):
    store = AgentStore(tmp_path / "a.db")
    sid = store.create_session("t")
    events = []
    run_turn(store=store, session_id=sid, user_text="loop forever",
             model=AlwaysToolModel(ToolCall("list_strategies", {})), emit=events.append)
    assert events[-1].kind == "turn.error"
    assert sum(e.kind == "tool.started" for e in events) == 6
    assert store.list_messages(sid)[-1]["role"] == "assistant"
```

- [ ] **Step 2: Run to verify failure**

Run: `.venv/bin/python -m pytest interfaces/tests/agent/test_loop.py -q` → FAIL, module does not exist.

- [ ] **Step 3: Implement**

Build the message list from stored history, call the model, dispatch each `ToolCall` through `TOOL_DISPATCH` **after** `is_order_capable_name` (the gate is inside `_dispatch`, so call that), feed `{"error": ...}` back to the model on failure rather than raising, and stop after `MAX_STEPS`. Persist the user message before the first model call and the assistant message before `turn.done`.

- [ ] **Step 4: Verify**

Run: `.venv/bin/python -m pytest interfaces/tests/agent/test_loop.py -q` → PASS.

- [ ] **Step 5: Commit**

```bash
git add interfaces/src/tradex_interfaces/agent/loop.py interfaces/tests/agent/test_loop.py
git commit -m "feat(agent): add the bounded tool-calling loop"
```

### Task 8: SSE routes

**Size:** M
**Files:**
- Create: `interfaces/src/tradex_interfaces/routes/agent.py`
- Modify: `interfaces/src/tradex_interfaces/fastapi_app.py` (include the router near the chart router)
- Test: `interfaces/tests/test_routes_agent.py`

**Interfaces:**
- Produces: `GET /api/agent/tools` → `{"tools": TOOL_SPECS}` (the Cockpit's only schema source).
- Produces: `GET /api/agent/models` → `{"models": [{"id", "name", "context"}], "default": str}` read from `TRADEX_AGENT_MODEL` plus a static provider list; the Cockpit's model picker keeps working without its own OpenRouter call.
- Produces: `POST /api/agent/sessions` → `{"session_id": str}`; `GET /api/agent/sessions` → list; `GET /api/agent/sessions/{id}/messages` → list.
- Produces: `POST /api/agent/sessions/{id}/messages` body `{"text": str, "model": str | None}` → `text/event-stream`, `Cache-Control: no-cache`, `X-Accel-Buffering: no`; 413 when `len(text) > 8000`; 404 for an unknown session; 401/403 by `require_auth` + `require_csrf_if_session`.
- Produces: `GET /api/agent/sessions/{id}/events?after=<id>` (or `Last-Event-ID`) → replay of stored events, then `turn.done` boundary, so a reload mid-turn reconstructs the transcript.
- Produces: `GET /api/agent/runs/{run_id}` and `GET /api/agent/sessions/{id}/runs`.

- [ ] **Step 1: Write the failing tests** — with two module-level helpers: `_sse(text) -> list[dict]` parsing each `id:`/`event:`/`data:` block, and `client` a `TestClient(create_app(...))` fixture with the agent store pointed at `tmp_path`.

```python
def test_a_turn_streams_tool_events_then_done(client, monkeypatch):
    sid = client.post("/api/agent/sessions").json()["session_id"]
    r = client.post(f"/api/agent/sessions/{sid}/messages", json={"text": "list strategies"},
                    headers={"accept": "text/event-stream"})
    assert r.headers["content-type"].startswith("text/event-stream")
    kinds = [b["event"] for b in _sse(r.text)]
    assert kinds[-1] == "turn.done" and "tool.finished" in kinds

def test_an_oversized_message_is_refused_before_any_model_call(client):
    sid = client.post("/api/agent/sessions").json()["session_id"]
    r = client.post(f"/api/agent/sessions/{sid}/messages", json={"text": "x" * 8001})
    assert r.status_code == 413

def test_a_malformed_body_is_a_client_error(client):
    sid = client.post("/api/agent/sessions").json()["session_id"]
    assert client.post(f"/api/agent/sessions/{sid}/messages", content=b"not json").status_code == 422

def test_replay_after_an_event_id_does_not_duplicate(client):
    sid = client.post("/api/agent/sessions").json()["session_id"]
    first = _sse(client.post(f"/api/agent/sessions/{sid}/messages", json={"text": "list"}).text)
    last_id = first[-1]["id"]
    replayed = _sse(client.get(f"/api/agent/sessions/{sid}/events?after={last_id}").text)
    assert replayed == []
```

- [ ] **Step 2: Run to verify failure**

Run: `.venv/bin/python -m pytest interfaces/tests/test_routes_agent.py -q` → FAIL, 404 on every route.

- [ ] **Step 3: Implement**

`StreamingResponse` over a generator that calls `run_turn` with `emit` pushing into a `queue.Queue`; a sentinel `None` ends the generator. Put the store on `app.state.agent_store` (lazily created, path from env) so tests can swap it. Register with `dependencies=[Depends(require_auth), Depends(require_csrf_if_session)]`, matching the orders router pattern.

- [ ] **Step 4: Verify**

Run: `.venv/bin/python -m pytest interfaces/tests/test_routes_agent.py interfaces/tests/test_agent_server.py -q` → PASS.

- [ ] **Step 5: Commit**

```bash
git add interfaces/src/tradex_interfaces/routes/agent.py interfaces/src/tradex_interfaces/fastapi_app.py interfaces/tests/test_routes_agent.py
git commit -m "feat(agent): expose sessions and turns over SSE"
```

---

## Phase 2 — The Cockpit becomes the UI

### Task 9: BFF proxy, and delete the duplicated client

**Size:** M
**Files:**
- Create: `tradex-cockpit/app/api/agent/[...path]/route.ts`
- Delete: `tradex-cockpit/lib/agent/runner.ts`, `lib/agent/prompt.ts`, `lib/mcp/`, `lib/tradex/`, `lib/db/`, `app/api/chat/`, `app/api/tool-calls/`, `app/api/backtest-runs/`, `app/api/reports/`, `app/api/models/`, `app/api/tradex/`
- Modify: `tradex-cockpit/lib/config/env.ts` (`TRADEX_API_BASE`, `TRADEX_API_KEY`; drop `TRADEX_MCP_*`, `AGENT_PROVIDER`, `OPENROUTER_*`)
- Modify: `tradex-cockpit/tests/unit/env.test.ts` (asserts the old defaults), delete `tests/unit/tradex-tools.test.ts`, `tests/unit/tradex-normalize.test.ts`, `tests/integration/mcp-client.test.ts`, `tests/integration/mock-mcp-server.mjs`
- Modify: `tradex-cockpit/package.json` (drop `@modelcontextprotocol/sdk`, `@ai-sdk/*`, `ai`, `better-sqlite3`, `drizzle-*`)
- Test: `tradex-cockpit/tests/unit/bff-proxy.test.ts`

**Interfaces:**
- Produces: `GET|POST /api/agent/<rest>` → `${TRADEX_API_BASE}/api/agent/<rest}` with `X-API-Key: TRADEX_API_KEY`, body and `text/event-stream` passed through unbuffered. The session id travels in the path, so no header plumbing is needed.
- Produces: `getEnv()` shape `{TRADEX_API_BASE, TRADEX_API_KEY, UI_TITLE}`.

- [ ] **Step 1: Write the failing test**

```ts
it("forwards the api key server-side and streams the body back", async () => {
  const res = await GET(new NextRequest("http://x/api/agent/tools"), { params: Promise.resolve({ path: ["tools"] }) });
  expect(fetchMock).toHaveBeenCalledWith("http://v4/api/agent/tools", expect.objectContaining({
    headers: expect.objectContaining({ "x-api-key": "secret" }),
  }));
  expect(res.headers.get("content-type")).toContain("text/event-stream");
});
```

- [ ] **Step 2: Run to verify failure**

Run: `cd tradex-cockpit && pnpm test:run` → FAIL, route does not exist.

- [ ] **Step 3: Implement**

A catch-all handler that rebuilds the upstream URL from `params.path`, copies method/body/`accept`, adds the key, and returns `new Response(upstream.body, { status, headers })` — never `await upstream.text()`, which would buffer the stream. Delete the listed directories in the same commit; `pnpm build` must stay green.

- [ ] **Step 4: Verify**

Run: `cd tradex-cockpit && pnpm test:run && pnpm build` → PASS, and `grep -r "modelcontextprotocol" lib app` returns nothing.

- [ ] **Step 5: Commit**

```bash
cd tradex-cockpit && git add -A && git commit -m "refactor: proxy the agent API instead of spawning MCP and re-implementing tools"
```

### Task 10: Chat with a live tool timeline

**Size:** L
**Files:**
- Create: `tradex-cockpit/lib/agent/stream.ts` (`useAgentStream`), `components/chat/ChatPanel.tsx`, `components/chat/MessageList.tsx`, `components/chat/ToolTimeline.tsx`
- Modify: `tradex-cockpit/app/page.tsx` (becomes a layout that composes panels)
- Test: `tradex-cockpit/tests/unit/agent-stream.test.ts`, `tests/unit/chat-panel.test.tsx`

**Interfaces:**
- Consumes: `POST /api/agent/sessions/{id}/messages` and `GET .../events?after=` from Task 8.
- Produces: `useAgentStream({ sessionId, onEvent })` with `send(text)`, `status: "idle" | "streaming" | "error"`, `abort()`, and `lastEventId` persisted to `sessionStorage` per session so a reload resumes.
- Produces: `ToolTimeline` rendering `{tool, status, duration_ms, args, error}` newest-first, `status ∈ {"running","ok","error"}`.

- [ ] **Step 1: Write the failing tests**

```tsx
it("appends deltas and shows a running tool as running", async () => {
  render(<ChatPanel sessionId="s1" />);
  await userEvent.type(screen.getByRole("textbox"), "list strategies{Enter}");
  await waitFor(() => expect(screen.getByText("here they are")).toBeInTheDocument());
  expect(screen.getByText("list_strategies")).toHaveAttribute("data-status", "ok");
});

it("resumes from the last event id after a reload", async () => {
  sessionStorage.setItem("agent:lastEventId:s1", "7");
  render(<ChatPanel sessionId="s1" />);
  expect(fetchMock).toHaveBeenCalledWith(expect.stringContaining("/events?after=7"), expect.anything());
});
```

- [ ] **Step 2: Run to verify failure**

Run: `cd tradex-cockpit && pnpm test:run` → FAIL, components do not exist.

- [ ] **Step 3: Implement**

Read the SSE body with `getReader()` + a line splitter (EventSource cannot POST). Parse `id:`/`event:`/`data:` blocks; ignore `id` gaps. Delete the 2-second `setInterval` polling — tool state now arrives as events. Keep the model picker driving `body.model`.

- [ ] **Step 4: Verify**

Run: `cd tradex-cockpit && pnpm test:run && pnpm build` → PASS.

- [ ] **Step 5: Commit**

```bash
cd tradex-cockpit && git add -A && git commit -m "feat(ui): stream turns and tool calls instead of polling"
```

### Task 11: Run detail — equity, drawdown, trades

**Size:** L
**Files:**
- Create: `tradex-cockpit/app/runs/page.tsx`, `app/runs/[id]/page.tsx`, `components/run/EquityChart.tsx`, `components/run/TradesTable.tsx`, `components/run/MetricsGrid.tsx`
- Test: `tradex-cockpit/tests/unit/run-detail.test.tsx`

**Interfaces:**
- Consumes: `GET /api/agent/sessions/{id}/runs` and `/api/agent/runs/{id}` (Task 8) with `{metrics, equity_curve, drawdown_episodes, trades, as_of, source}`.
- Produces: `MetricsGrid` labelling `num_trades` as **"Fills"** and `num_round_trips` as **"Round trips"**; a run missing `num_round_trips` shows "—" and a tooltip "ambiguous for multi-symbol runs", never a guessed number.

- [ ] **Step 1: Write the failing tests**

```tsx
it("labels fills and round trips separately", () => {
  render(<MetricsGrid metrics={{ num_trades: 55, num_round_trips: 27 }} />);
  expect(screen.getByText("Fills").nextSibling).toHaveTextContent("55");
  expect(screen.getByText("Round trips").nextSibling).toHaveTextContent("27");
});

it("shows a dash rather than a guess when round trips are unavailable", () => {
  render(<MetricsGrid metrics={{ num_trades: 55, num_round_trips: null }} />);
  expect(screen.getByText("Round trips").nextSibling).toHaveTextContent("—");
});
```

- [ ] **Step 2: Run to verify failure**

Run: `cd tradex-cockpit && pnpm test:run` → FAIL.

- [ ] **Step 3: Implement**

`EquityChart` with `lightweight-charts` (now actually used): an area series over `equity_curve`, indices as time since the array carries no timestamps — label the x-axis "bar" and say so in the caption. `TradesTable` from `trades` with side/entry/exit/pnl. Drawdown episodes as a table with peak, trough, recovery, depth.

- [ ] **Step 4: Verify**

Run: `cd tradex-cockpit && pnpm test:run && pnpm build` → PASS.

- [ ] **Step 5: Commit**

```bash
cd tradex-cockpit && git add -A && git commit -m "feat(ui): add run detail with equity, drawdown episodes and trades"
```

### Task 12: Sessions and reports

**Size:** M
**Files:**
- Create: `interfaces/src/tradex_interfaces/agent/reports.py`, `tradex-cockpit/app/sessions/page.tsx`, `app/reports/page.tsx`, `components/reports/ReportView.tsx`
- Modify: `interfaces/src/tradex_interfaces/agent/store.py` (+`save_report`, `list_reports`), `routes/agent.py` (+`POST/GET /api/agent/reports`)
- Test: `interfaces/tests/agent/test_reports.py`, `tradex-cockpit/tests/unit/reports.test.tsx`

**Interfaces:**
- Produces: `POST /api/agent/reports` body `{session_id, title, run_ids: [str]}` → `{report_id, markdown}` where the markdown is generated **from the stored run rows**, not from the model, so it cannot invent a number.
- Produces: `GET /api/agent/reports?session_id=` → list; the UI links report → runs → run detail.

- [ ] **Step 1: Write the failing tests**

```python
def test_a_report_quotes_the_stored_metrics_not_a_model_paragraph(client, monkeypatch):
    # _sid(client) creates a session and returns its id; _seed_run inserts a run row.
    monkeypatch.setattr("tradex_interfaces.agent.loop.get_chat_model",
                        lambda *a, **k: pytest.fail("a report must not call a model"))
    run_id = _seed_run(client, metrics={"sharpe": 1.23, "num_trades": 4, "num_round_trips": 2})
    body = client.post("/api/agent/reports",
                       json={"session_id": _sid(client), "title": "r", "run_ids": [run_id]}).json()
    assert "1.23" in body["markdown"]
    assert "| Round trips | 2 |" in body["markdown"]
    assert "| Fills | 4 |" in body["markdown"]
```

- [ ] **Step 2: Run to verify failure**

Run: `.venv/bin/python -m pytest interfaces/tests/agent/test_reports.py -q` → FAIL, 404.

- [ ] **Step 3: Implement**

A pure `render_report(runs: list[dict]) -> str` in `agent/reports.py` (one section per run: strategy, symbol, window, as_of, metrics table with fills/round trips separated, limitations). The route reads rows, calls the pure function, stores the markdown and returns it.

- [ ] **Step 4: Verify**

Run: `.venv/bin/python -m pytest interfaces/tests/agent/test_reports.py -q` → PASS; `cd tradex-cockpit && pnpm test:run && pnpm build` → PASS.

- [ ] **Step 5: Commit**

```bash
git add interfaces/src/tradex_interfaces/agent/reports.py interfaces/src/tradex_interfaces/agent/store.py interfaces/src/tradex_interfaces/routes/agent.py interfaces/tests/agent/test_reports.py
cd tradex-cockpit && git add -A && git commit -m "feat: add deterministic reports and session history"
```

---

## Phase 3 — Data spine, evals, operations

### Task 13: `data_coverage` — the lake must be able to say where it ends

**Size:** S
**Files:**
- Modify: `interfaces/src/tradex_interfaces/agent/tools.py` (+`data_coverage`), `schemas.py` (+allowlist entry, +spec)
- Test: `interfaces/tests/test_agent_tools.py`

**Interfaces:**
- Produces: `data_coverage(symbol: str | None = None, exchange: str = "NSE") -> {"symbol", "first", "last", "sessions", "source": "datalake"}`, reading `ParquetStorage.date_range` (or symbol count when `symbol is None`).
- Produces: `TOOL_SPECS` entry; `TOOL_DISPATCH["data_coverage"]`; the system prompt tells the model to call it **before** reporting an empty window.

- [ ] **Step 1: Write the failing test**

```python
def test_coverage_matches_the_store_it_reads():
    from tradex_market_data.parquet_storage import ParquetStorage
    _, stored_last = ParquetStorage("data/").date_range("RELIANCE")
    out = data_coverage(symbol="RELIANCE")
    assert out["last"] == stored_last.isoformat()
    assert out["source"] == "datalake"
```

- [ ] **Step 2: Run to verify failure** → `KeyError: 'data_coverage'`.

- [ ] **Step 3: Implement** — one call to `ParquetStorage(...).date_range(symbol)`; return ISO strings; `None` fields when the symbol has no data at all. Update `TOOL_SPECS` and the allowlist together (the import-time drift guard now raises rather than asserting, so a mismatch fails loudly).

- [ ] **Step 4: Verify** — `pytest interfaces/tests/test_agent_tools.py -q` → PASS.

- [ ] **Step 5: Commit**

```bash
git add interfaces/src/tradex_interfaces/agent/tools.py interfaces/src/tradex_interfaces/agent/schemas.py interfaces/tests/test_agent_tools.py
git commit -m "feat(agent): let the lake report its own coverage"
```

### Task 14: Grounding evals

**Size:** M
**Files:**
- Create: `interfaces/tests/agent_evals/test_grounding.py`, `interfaces/tests/agent_evals/cases.yaml`
- Test: itself

**Interfaces:**
- Consumes: `run_turn` with a `ScriptedModel` that follows the case's scripted tool calls.
- Produces: `cases.yaml` entries `{id, question, scripted_tool_calls, must_call, must_not_say: [str], must_say: [str]}`; each case asserts the emitted events contain `must_call`, and the final text contains every `must_say` and none of `must_not_say`.

- [ ] **Step 1: Write the failing cases** — start with five: (a) an empty window must mention the lake's last bar, (b) "how many trades" must not conflate fills and round trips, (c) a rejected tool call must be reported as an error and not as "no data", (d) a truncated history must say it was truncated, (e) the tool list handed to the model contains no name for which `is_order_capable_name()` is true.

- [ ] **Step 2: Run** — `pytest interfaces/tests/agent_evals -q` → FAIL on the cases the current prompt gets wrong.

- [ ] **Step 3: Implement** — reuse the `ScriptedModel` from Task 7's `conftest.py`, plus one `SYSTEM_PROMPT` addition in `agent/prompt.py` (created in Task 7) per case that fails. Smoke-check the phrase rules against the Cockpit's original prompt in `git show 12b5428:tradex-cockpit/lib/agent/prompt.ts` if the source is needed after Task 9 deletes it — but do not re-add a second prompt.

- [ ] **Step 4: Verify** — PASS, and the "no order tool" case still passes after adding `data_coverage`.

- [ ] **Step 5: Commit**

```bash
git add interfaces/tests/agent_evals interfaces/src/tradex_interfaces/agent/prompt.py
git commit -m "test(agent): pin grounding behaviour with scripted evals"
```

### Task 15: Deploy and operate both halves

**Size:** M
**Files:**
- Create: `tradex-cockpit/Dockerfile`, `tradex-cockpit/.dockerignore`
- Modify: `deploy/compose.yml` (+`cockpit` service, `TRADEX_UI_ORIGIN=http://localhost:3000`, `cap_drop: [ALL]`, `read_only: true` with a tmpfs, memory limit)
- Modify: `deploy/Dockerfile` (install the `agent` extra)
- Modify: `CLAUDE.md` (point at the cockpit path and the agent routes)
- Test: `tradex-cockpit/tests/e2e/smoke.spec.ts`

**Interfaces:**
- Produces: compose services `api` (v4, `/metrics`, `/api/agent/*`) and `cockpit` (port 3000, `TRADEX_API_BASE=http://api:8000`).
- Produces: `pnpm test:e2e` passing one spec: load `/`, send a prompt, see a tool row and a `turn.done`-derived completed state.

- [ ] **Step 1: Write the failing e2e spec** — navigate, type, assert the tool timeline shows one row with `data-status` reaching `ok` (the app talks to a stub v4 container in the compose test profile).

- [ ] **Step 2: Run** — `cd tradex-cockpit && pnpm test:e2e` → FAIL ("no tests found" today; then a real failure).

- [ ] **Step 3: Implement** — multi-stage Dockerfile (`pnpm fetch` → `next build` → `node server.js` as uid 10001), compose wiring, and the `CLAUDE.md` paragraph naming `tradex-cockpit/`, `/api/agent/tools` as the schema source, and the read-only boundary.

- [ ] **Step 4: Verify** — `pnpm test:e2e` → PASS; `docker compose -f deploy/compose.yml config` → exit 0.

- [ ] **Step 5: Commit**

```bash
git add deploy tradex-cockpit/Dockerfile tradex-cockpit/.dockerignore tradex-cockpit/tests/e2e CLAUDE.md
git commit -m "chore: ship the cockpit beside the api and document both"
```

### Task 16: Sync the lake, then prove the product end to end

**Size:** S (ops, no code)
**Files:** none
**Interfaces:** consumes Task 13's `data_coverage`.

- [ ] **Step 1:** Run `python trading/scripts/datalake_stats.py` and record the current last bar.
- [ ] **Step 2:** Run `python trading/scripts/backfill_parquet.py --universe nifty500 --timeframe 1m --broker dhan --skip-existing` (or `tradex sync --start <last+1> --budget 480`).
- [ ] **Step 3:** Confirm with `data_coverage("RELIANCE")` that `last` is the previous trading day, and with `pytest interfaces/tests/agent_evals -q` that case (a) now passes against real data.
- [ ] **Step 4:** Run one real prompt through the UI: "backtest sma_cross on RELIANCE for October 2026 and show me the run". Check the run page's round-trip count against `num_trades`.
- [ ] **Step 5: Commit** nothing; report the before/after `last` bar.

---

## Sequencing

| Phase | Tasks | Ships |
|---|---|---|
| 0 | 1–3 | A tool server that cannot lie about why a call failed |
| 1 | 4–8 | `POST /api/agent/sessions/{id}/messages` streaming real turns |
| 2 | 9–12 | A Cockpit with no Python child, no local schema copy, no polling |
| 3 | 13–16 | Coverage-aware answers, grounded evals, one command to run it |

Tasks 1–3 are independent of 4–8 and can land first as a small PR. Tasks 9–12 depend on 8. Task 14 depends on 7 and 13. Task 16 is last because it changes the data the evals run against.

## Out of scope (deliberately)

Live order placement from the Cockpit (v4's orders API stays where it is; the cockpit never gets it), multi-market data sources, options analytics, alpha zoos, swarms, scheduled research, and the Cockpit becoming a multi-user service. Every one of those is a product in `vibe-trading/` and a different project here.
