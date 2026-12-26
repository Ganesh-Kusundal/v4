# MCP Exposure for DuckDB & Broker Common Interface Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Expose both the DuckDB parquet datalake (`data/ohlcv`) and the live Broker Common Interface (`BaseBroker` services on FastAPI `app.state`) through working, client-ready MCP servers (unified `tradex-agent` stdio + HTTP `/api/mcp`, plus runnable `duck-analytics` FastMCP) and register them in repo-root `.mcp.json`.

**Architecture:** `tradex_agent.server.handle_request` remains the single read-only JSON-RPC 2.0 dispatcher over an allowlisted tool registry. We make `tradex_agent.services` thread/request-isolated via `ContextVar`, add the missing read-only broker common-interface tools (`get_market_depth`, `get_broker_status`), mount a loopback-only `POST /api/mcp` route on FastAPI that binds live `app.state` broker services per request, and upgrade `.venv/bin/tradex-agent` (`agent_bridge.py`) to run DuckDB/datalake tools locally while transparently forwarding live broker/app tools to `POST {TRADEX_API_URL}/api/mcp` with actionable offline errors. Separately, we install the `mcp>=1.0,<2` extra for `tradex-duckdb`, fix its stale docs, add unit tests for `duck_analytics.mcp.server`, and register both servers in `.mcp.json`.

**Tech Stack:** Python 3.12, FastAPI, Pydantic v2, `httpx`, `contextvars`, `duckdb`, `mcp>=1.0,<2` (FastMCP), `pytest`, `uv`.

**Spec:** User opted out of brainstorming questions ("skip quesitons and continue"); sensible defaults recorded here: Python-native MCP over existing `tradex-agent` + `duck-analytics` packages, strictly read-only (no order placement/modification/cancellation), loopback-only HTTP MCP on `http://127.0.0.1:8000/api/mcp` matching `scripts/dev_stack.sh`, and repo-root `.mcp.json` registration.

## Global Constraints

- Python `>=3.12`; workspace managed by `uv` from repo root.
- Strict read-only MCP boundary: `is_order_capable_name(name)` MUST be `False` for every tool; no `confirm` or `arm` tools; `set(ALLOWED_TOOL_NAMES) == set(TOOL_ARG_MODELS) == set(TOOL_DISPATCH) == {s["name"] for s in TOOL_SPECS}`; every arg model MUST set `extra="forbid"`.
- `import-linter` contracts in `pyproject.toml`: `tradex_agent` MUST NOT import `tradex_interfaces`, `tradex_runtime`, or `tradex_brokers`; `duck_analytics` MUST NOT import any `tradex_*` package except `tradex_domain`.
- All FastAPI routes in OpenAPI MUST live under `/api/` (`tests/test_removed_surfaces.py`), and `interfaces/contracts/schema.json` MUST match `render_schema()` (`interfaces/tests/test_schema_snapshot_matches.py`) after any route change.
- `POST /api/mcp` MUST enforce loopback-only access (`127.0.0.1`, `::1`, `localhost`, `testclient`), matching `/metrics` in `interfaces/src/tradex_interfaces/fastapi_app.py`.
- `duck_analytics.mcp.server` MUST stay on `mcp>=1.0,<2` (`mcp` 2.0 removed `mcp.server.fastmcp`).
- No regression in `ruff check` or complexity ratchets (`pyproject.toml`).

## Review Focus

- Concurrent `/api/mcp` and `/api/agent` requests sharing the FastAPI process must not leak or clobber each other's `AgentServices` binding → pinned by `test_services_are_context_isolated_across_threads` in Task 1.
- Non-loopback client attempting to call `POST /api/mcp` must be rejected with HTTP `403` before invoking any tool → pinned by `test_mcp_endpoint_rejects_non_loopback_client` in Task 2.
- JSON-RPC notifications (no `id`, e.g. `notifications/initialized`) and invalid non-object JSON payloads sent to `POST /api/mcp` must return HTTP `202` (empty) and JSON-RPC `-32600` respectively rather than `500` → pinned by `test_mcp_endpoint_accepts_notification_with_202` and `test_mcp_endpoint_rejects_non_object_json_with_invalid_request` in Task 2.
- When FastAPI (`127.0.0.1:8000`) is stopped, calling a broker tool (`get_quote`) through `agent_bridge` must return `isError: true` with an actionable `./scripts/dev_stack.sh start` message while DuckDB tools (`query_datalake_sql`) continue working locally → pinned by `test_bridge_returns_actionable_error_when_backend_down` and `test_bridge_runs_datalake_tool_locally_without_backend` in Task 3.
- Out-of-range `levels` (`0`, `31`, non-int) or unknown keys on `get_market_depth` must be rejected at schema validation before touching the broker depth service → pinned by `test_get_market_depth_rejects_out_of_range_levels_and_unknown_keys` in Task 1.

---

## File Structure

- Modify: `agent/src/tradex_agent/services.py` — `ContextVar`-backed `AgentServices` binding + `depth` field wired in `install_from_state`.
- Modify: `agent/src/tradex_agent/schemas.py` — add `GetMarketDepthArgs`, register `get_market_depth` and `get_broker_status` in `ALLOWED_TOOL_NAMES`, `TOOL_ARG_MODELS`, `TOOL_SPECS`.
- Modify: `agent/src/tradex_agent/tools.py` — implement `get_market_depth` and `get_broker_status`.
- Modify: `agent/src/tradex_agent/server.py` — register `get_market_depth` and `get_broker_status` in `TOOL_DISPATCH` and add `if __name__ == "__main__": main()`.
- Create: `interfaces/src/tradex_interfaces/routes/mcp.py` — loopback-only `POST /api/mcp` JSON-RPC 2.0 router binding `app.state` services per request.
- Modify: `interfaces/src/tradex_interfaces/fastapi_app.py` — include `mcp_router`.
- Modify: `interfaces/contracts/schema.json` — regenerated OpenAPI schema snapshot.
- Modify: `interfaces/src/tradex_interfaces/agent_bridge.py` — hybrid stdio bridge running local DuckDB/backtest tools in-process and proxying live broker/app tools to `POST {api_url}/api/mcp`.
- Modify: `pyproject.toml` — include `"tradex-duckdb[mcp]"` in `[dependency-groups].dev` so `mcp>=1.0,<2` is installed in the root `.venv`.
- Modify: `services/duckdb-analytics/README.md` & `services/duckdb-analytics/src/duck_analytics/mcp/server.py` — sync documented tool list with the 9 actual `@mcp.tool()` functions.
- Create: `services/duckdb-analytics/tests/test_mcp_server.py` — unit tests for `duck_analytics.mcp.server`.
- Create: `interfaces/tests/test_mcp_route.py` — FastAPI `/api/mcp` route + loopback + notification + broker tool tests.
- Create: `interfaces/tests/test_agent_bridge.py` — stdio bridge local vs HTTP-proxy + offline fallback tests.
- Modify: `interfaces/tests/agent/test_tool_registry.py` — tests for `ContextVar` isolation, `get_market_depth`, `get_broker_status`.
- Create: `.mcp.json` — repo-root MCP server config registering `tradex` and `duck-analytics`.

---

### Task 1: ContextVar Service Isolation & Broker Common-Interface Tools in `tradex_agent`

**Files:**
- Modify: `agent/src/tradex_agent/services.py:22-73,128-135`
- Modify: `agent/src/tradex_agent/schemas.py:40-69,528-561,1123-1139`
- Modify: `agent/src/tradex_agent/tools.py:520-610`
- Modify: `agent/src/tradex_agent/server.py:26-55,169-198,311-312`
- Test: `interfaces/tests/agent/test_tool_registry.py`

**Interfaces:**
- Consumes: `tradex_agent.services.AgentServices`, `tradex_agent.tools._service`, `tradex_agent.tools._api`, `tradex_agent.tools._with_index_fallback`, `tradex_agent.tools._canonical_id`.
- Produces:
  - `AgentServices.depth: Any = None` and `install_from_state(state)` binds `depth=getattr(state, "depth", None)` into a `ContextVar[AgentServices | None]`.
  - `get_market_depth(*, symbol: str, exchange: str = "NSE", levels: int = 5, broker: str | None = None) -> dict[str, Any]`
  - `get_broker_status() -> dict[str, Any]`
  - `tradex_agent.server` runnable directly via `python -m tradex_agent.server`.

- [ ] **Step 1: Write failing tests in `interfaces/tests/agent/test_tool_registry.py`**

Add tests covering:
1. `test_services_are_context_isolated_across_threads`: thread A installs `AgentServices(quotes=qA)` and waits on a `threading.Barrier(2)` while thread B installs `AgentServices(quotes=qB)`; each thread verifies `services.current().quotes` is its own instance after the barrier.
2. `test_get_market_depth_calls_depth_service_with_index_fallback`: binds `AgentServices(depth=fake_depth)`, calls `server.handle_request` with `name="get_market_depth"`, `arguments={"symbol": "RELIANCE", "levels": 5}`, asserts `isError` is absent and `depth.depth("NSE:RELIANCE", 5, None)` was called.
3. `test_get_market_depth_rejects_out_of_range_levels_and_unknown_keys`: asserts `TOOL_ARG_MODELS["get_market_depth"].model_validate(...)` raises `ValidationError` for `levels=0`, `levels=31`, `levels=True`, and `{"symbol": "RELIANCE", "bogus": 1}`.
4. `test_get_broker_status_calls_system_status_route`: monkeypatches `tradex_agent.tools._api` to return `{"status": "ok", "ready": True, "brokers": []}`, calls `server.handle_request` for `get_broker_status`, asserts `isError` is absent and `status == "ok"`.

- [ ] **Step 2: Run new tests to verify they fail**

Run: `.venv/bin/python -m pytest interfaces/tests/agent/test_tool_registry.py -k "context_isolated or market_depth or broker_status" -v`
Expected: FAIL (`KeyError` / missing tools / global overwrite across threads).

- [ ] **Step 3: Update `agent/src/tradex_agent/services.py` for `ContextVar` isolation and `depth`**

1. Add `depth: Any = None` field to `AgentServices`.
2. Replace `_installed: AgentServices | None = None` with `_installed: ContextVar[AgentServices | None] = ContextVar("tradex_agent_services", default=None)`.
3. Update `install(services)` to call `_installed.set(services)` and `current()` to return `_installed.get() or AgentServices()`.
4. In `install_from_state(state)`, pass `depth=getattr(state, "depth", None)`.

- [ ] **Step 4: Add `get_market_depth` and `get_broker_status` to `schemas.py`, `tools.py`, and `server.py`**

1. In `agent/src/tradex_agent/schemas.py`:
   - Add `"get_broker_status"` and `"get_market_depth"` to `ALLOWED_TOOL_NAMES` (sorted).
   - Add `GetMarketDepthArgs(_ToolArgs)` with `symbol: str`, `exchange: str = "NSE"`, `levels: StrictInt = Field(default=5, ge=1, le=30)`, `broker: str | None = None` (using `pydantic.Field`).
   - Add `"get_market_depth": GetMarketDepthArgs` and `"get_broker_status": NoArgs` to `TOOL_ARG_MODELS`.
   - Add matching MCP `TOOL_SPECS` entries for `get_market_depth` (properties: `symbol`, `exchange`, `levels` 1–30, `broker`; required: `["symbol"]`) and `get_broker_status` (empty properties).
2. In `agent/src/tradex_agent/tools.py`:
   - Implement `get_market_depth(*, symbol: str, exchange: str = "NSE", levels: int = 5, broker: str | None = None) -> dict[str, Any]` calling `_service("depth").depth(iid, int(levels), broker)` via `_with_index_fallback` and returning `dict(payload)`.
   - Implement `get_broker_status() -> dict[str, Any]` calling `dict(_api("GET", "/api/system/status"))`.
3. In `agent/src/tradex_agent/server.py`:
   - Import `get_broker_status`, `get_market_depth` from `tradex_agent.tools`.
   - Add `"get_broker_status": _call_tool("get_broker_status", get_broker_status)` and `"get_market_depth": _call_tool("get_market_depth", get_market_depth)` to `TOOL_DISPATCH`.
   - Add `if __name__ == "__main__": main()` at the bottom of `server.py`.

- [ ] **Step 5: Run tests and safety/boundary gates**

Run:
- `.venv/bin/python -m pytest interfaces/tests/test_agent_server.py interfaces/tests/test_agent_safety.py interfaces/tests/agent/ -q`
- `printf '{"jsonrpc":"2.0","id":1,"method":"ping"}\n' | .venv/bin/python -m tradex_agent.server`
Expected: All tests PASS; stdout outputs `{"jsonrpc": "2.0", "id": 1, "result": {}}`.

- [ ] **Step 6: Commit**

```bash
git add agent/src/tradex_agent/services.py agent/src/tradex_agent/schemas.py agent/src/tradex_agent/tools.py agent/src/tradex_agent/server.py interfaces/tests/agent/test_tool_registry.py
git commit -m "feat(agent): isolate AgentServices via ContextVar and expose broker depth/status MCP tools"
```

---

### Task 2: Loopback-Only `POST /api/mcp` Endpoint on FastAPI

**Files:**
- Create: `interfaces/src/tradex_interfaces/routes/mcp.py`
- Modify: `interfaces/src/tradex_interfaces/fastapi_app.py:848-857`
- Modify: `interfaces/contracts/schema.json` (via `export_schema`)
- Test: `interfaces/tests/test_mcp_route.py`

**Interfaces:**
- Consumes: `tradex_agent.server.handle_request`, `tradex_agent.services.install_from_state`, `tradex_agent.services.install`.
- Produces:
  - `tradex_interfaces.routes.mcp.router` (`APIRouter(prefix="/api", tags=["mcp"])`) exposing `POST /api/mcp`.
  - Wire contract:
    - Request body: JSON-RPC 2.0 object (`{"jsonrpc": "2.0", "id": ..., "method": ..., "params": ...}`).
    - Non-loopback client host (`not in {"127.0.0.1", "::1", "localhost", "testclient"}`) → HTTP `403`.
    - Non-object JSON body (e.g. `[]`, `null`, `"hi"`) → HTTP `400` with JSON-RPC `{"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}}`.
    - Notification (`id` is `None` or absent) → HTTP `202` with empty body.
    - Request (`id` present) → HTTP `200` with `{"jsonrpc": "2.0", "id": req_id, **body}` where `body = handle_request(payload)` executed in `asyncio.to_thread` with `app.state` services bound in the worker thread's `ContextVar` and unbound in `finally`.

- [ ] **Step 1: Write failing tests in `interfaces/tests/test_mcp_route.py`**

Using `fastapi.testclient.TestClient(create_app())`, write tests:
1. `test_mcp_endpoint_initialize_and_tools_list`: `POST /api/mcp` with `initialize` and `tools/list` returns HTTP `200`, `jsonrpc == "2.0"`, `serverInfo.name == "tradex-agent"`, and includes `get_quote`, `get_market_depth`, `get_broker_status`, `query_datalake_sql`.
2. `test_mcp_endpoint_dispatches_live_broker_quote_and_depth_from_app_state`: attaches fake `app.state.quotes` and `app.state.depth`, calls `POST /api/mcp` for `get_quote` and `get_market_depth`, asserts `isError` is absent and fake broker responses are returned; also verifies `services.current().quotes is None` after the request finishes.
3. `test_mcp_endpoint_accepts_notification_with_202`: posts `{"jsonrpc": "2.0", "method": "notifications/initialized"}`, asserts status `202` and empty body.
4. `test_mcp_endpoint_rejects_non_object_json_with_invalid_request`: posts `[]`, asserts status `400` and `error.code == -32600`.
5. `test_mcp_endpoint_rejects_non_loopback_client`: calls the endpoint handler directly (or overrides `request.client` host to `"192.168.1.50"`), asserts HTTP `403`.
6. `test_mcp_endpoint_denies_order_capable_tools`: posts `tools/call` for `place_order`, asserts `result.isError is True`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest interfaces/tests/test_mcp_route.py -v`
Expected: FAIL (`404 Not Found` or `ModuleNotFoundError`).

- [ ] **Step 3: Create `interfaces/src/tradex_interfaces/routes/mcp.py` and mount in `fastapi_app.py`**

1. Create `interfaces/src/tradex_interfaces/routes/mcp.py`:
   - Define `_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "testclient"})`.
   - Define `router = APIRouter(prefix="/api", tags=["mcp"])`.
   - Implement `async def mcp_rpc(request: Request) -> Response`:
     - Check `client.host in _LOOPBACK_HOSTS`; else raise `HTTPException(status_code=403, detail="mcp endpoint restricted to loopback")`.
     - Parse JSON via `await request.json()`; on parse error or `not isinstance(payload, dict)` return `JSONResponse(status_code=400, content={"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}})`.
     - If `payload.get("id") is None`: return `Response(status_code=202)`.
     - Capture `loop = asyncio.get_running_loop()`; define worker `def _run() -> dict[str, Any]` that calls `svc = install_from_state(request.app.state); svc.app, svc.loop = request.app, loop`, executes `handle_request(payload)` in `try`, and calls `install(None)` in `finally`.
     - `body = await asyncio.to_thread(_run)` and return `JSONResponse(content={"jsonrpc": "2.0", "id": payload.get("id"), **body})`.
2. In `interfaces/src/tradex_interfaces/fastapi_app.py`:
   - Import `mcp as _mcp_route` alongside `_agent_route` and add `_mcp_route.router` to the `include_router` tuple at lines 848-856.
3. Regenerate the OpenAPI schema snapshot:
   - Run: `.venv/bin/python -m tradex_interfaces.export_schema`

- [ ] **Step 4: Run tests including OpenAPI schema and namespace gates**

Run: `.venv/bin/python -m pytest interfaces/tests/test_mcp_route.py interfaces/tests/test_schema_snapshot_matches.py interfaces/tests/test_api_namespace.py tests/test_removed_surfaces.py -v`
Expected: All PASS.

- [ ] **Step 5: Commit**

```bash
git add interfaces/src/tradex_interfaces/routes/mcp.py interfaces/src/tradex_interfaces/fastapi_app.py interfaces/contracts/schema.json interfaces/tests/test_mcp_route.py
git commit -m "feat(interfaces): add loopback-only POST /api/mcp endpoint wired to live broker services"
```

---

### Task 3: Hybrid Stdio-to-HTTP Bridge in `tradex_interfaces.agent_bridge` (`.venv/bin/tradex-agent`)

**Files:**
- Modify: `interfaces/src/tradex_interfaces/agent_bridge.py:1-45`
- Test: `interfaces/tests/test_agent_bridge.py`

**Interfaces:**
- Consumes: `POST {api_url}/api/mcp` (from Task 2), `tradex_agent.server.handle_request`, `tradex_agent.schemas.ALLOWED_TOOL_NAMES`.
- Produces:
  - `DEFAULT_API_URL: str = "http://127.0.0.1:8000"`
  - `LOCAL_TOOLS: frozenset[str]` (the 11 datalake/DuckDB/backtest tools: `backtest`, `backtest_intraday_screener`, `data_coverage`, `get_market_breadth`, `get_market_overview`, `get_top_movers`, `list_strategies`, `market_history`, `query_datalake_sql`, `run_intraday_screener`, `screen_universe_momentum`)
  - `BACKEND_TOOLS: frozenset[str]` (`frozenset(ALLOWED_TOOL_NAMES) - LOCAL_TOOLS` — all 18 broker common-interface + live app tools)
  - `resolve_api_url(argv: list[str] | None = None, env: Mapping[str, str] | None = None) -> str | None` (supports `--offline`, `--api-url URL`, `TRADEX_API_URL`, defaults to `DEFAULT_API_URL`; empty string or `--offline` returns `None`)
  - `dispatch_bridged_request(request: dict[str, Any], *, api_url: str | None, client: httpx.Client | None = None) -> dict[str, Any]`
  - `serve_bridged(stdin: TextIO, stdout: TextIO, *, api_url: str | None = None, client: httpx.Client | None = None) -> None`
  - `main(argv: list[str] | None = None) -> None`

- [ ] **Step 1: Write failing tests in `interfaces/tests/test_agent_bridge.py`**

Write tests using `httpx.MockTransport` (no live network sockets):
1. `test_local_and_backend_tools_partition_allowlist`: `LOCAL_TOOLS | BACKEND_TOOLS == frozenset(ALLOWED_TOOL_NAMES)` and `LOCAL_TOOLS & BACKEND_TOOLS == frozenset()`.
2. `test_bridge_runs_datalake_tool_locally_without_backend`: calls `serve_bridged` with `api_url=None` for `list_strategies` and `query_datalake_sql` (with monkeypatched lake), asserts local execution succeeds without touching HTTP.
3. `test_bridge_proxies_broker_tool_to_fastapi_mcp`: configures `httpx.Client(transport=MockTransport(...))` capturing `POST http://127.0.0.1:8000/api/mcp`, sends `tools/call` for `get_quote` and `get_market_depth` through `serve_bridged`, asserts the HTTP request carried the JSON-RPC payload and the mocked broker response is written back to stdout.
4. `test_bridge_returns_actionable_error_when_backend_down`: configures `MockTransport` raising `httpx.ConnectError("refused")`, sends `tools/call` for `get_quote`, asserts `result.isError is True`, text mentions `http://127.0.0.1:8000` and `./scripts/dev_stack.sh start`.
5. `test_bridge_handles_notifications_and_non_object_json_lines`: sends `[]\n`, `notifications/initialized`, and `ping`, asserts `-32600` for `[]`, no output for notification, and `{}` for `ping`.
6. `test_resolve_api_url_precedence`: checks CLI `--offline` → `None`, `--api-url http://127.0.0.1:9000` → `"http://127.0.0.1:9000"`, `TRADEX_API_URL=""` → `None`, default → `"http://127.0.0.1:8000"`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest interfaces/tests/test_agent_bridge.py -v`
Expected: FAIL (`ImportError` for `serve_bridged` / `LOCAL_TOOLS`).

- [ ] **Step 3: Implement the hybrid bridge in `interfaces/src/tradex_interfaces/agent_bridge.py`**

Keep existing `services.bind(lake=_lake, overview_loader=_overview_loader, readiness=_readiness)` at import time, and add:
1. `DEFAULT_API_URL`, `LOCAL_TOOLS`, `BACKEND_TOOLS`, `resolve_api_url(...)`.
2. `dispatch_bridged_request(request, *, api_url, client=None)`:
   - For `method == "tools/call"` where `params` is a dict and `params.get("name") in BACKEND_TOOLS`:
     - If `api_url is None`: return `handle_request(request)` (preserves existing offline refusal behavior).
     - Otherwise `POST {api_url.rstrip('/')}/api/mcp` with `request` via `httpx.Client` (`timeout=30.0`), returning the response body (`{"result": ...}` or `{"error": ...}` stripped of `jsonrpc`/`id` so `serve_bridged` stamps them consistently).
     - Catch `(httpx.ConnectError, httpx.TimeoutException, httpx.HTTPError)` and return `{"result": {"content": [{"type": "text", "text": f"error: live trading backend not reachable at {api_url} (start with `./scripts/dev_stack.sh start`); DuckDB/datalake tools still work offline ({exc})"}], "isError": True}}`.
   - For all other methods (`initialize`, `ping`, `tools/list`, local `tools/call`, unknown/order-capable names): delegate directly to `handle_request(request)`.
3. `serve_bridged(stdin, stdout, *, api_url=None, client=None)` mirroring `tradex_agent.server.serve`'s line-by-line JSON-RPC framing (forgiving malformed JSON, `-32600` for non-object JSON, silent for notifications).
4. Update `main(argv=None)` to resolve `api_url = resolve_api_url(argv)` and call `serve_bridged(sys.stdin, sys.stdout, api_url=api_url)`.

- [ ] **Step 4: Run tests**

Run: `.venv/bin/python -m pytest interfaces/tests/test_agent_bridge.py interfaces/tests/test_mcp_route.py interfaces/tests/test_agent_server.py -v`
Expected: All PASS.

- [ ] **Step 5: Commit**

```bash
git add interfaces/src/tradex_interfaces/agent_bridge.py interfaces/tests/test_agent_bridge.py
git commit -m "feat(interfaces): bridge tradex-agent stdio MCP server to live FastAPI /api/mcp for broker tools"
```

---

### Task 4: Install `mcp` Extra, Sync Docs, and Test `duck-analytics` FastMCP Server

**Files:**
- Modify: `pyproject.toml:506-510` (add `[mcp]` extra to `tradex-duckdb` in `[dependency-groups].dev`)
- Modify: `uv.lock` (via `uv sync`)
- Modify: `services/duckdb-analytics/src/duck_analytics/mcp/server.py:8-18` (fix module docstring tool list)
- Modify: `services/duckdb-analytics/README.md:51-63` (fix README tool table)
- Create: `services/duckdb-analytics/tests/test_mcp_server.py`

**Interfaces:**
- Consumes: `duck_analytics.mcp.server` (`mcp`, `set_service`, `query`, `schema`, `list_symbols`, `date_range`, `resample`, `run_screener`, `run_breadth`, `run_rs_score`, `find_similar_patterns`), fixture `service` and `catalog` from `services/duckdb-analytics/tests/conftest.py`.
- Produces: runnable `.venv/bin/python -m duck_analytics.mcp.server` with verified 9-tool FastMCP registry.

- [ ] **Step 1: Add `"tradex-duckdb[mcp]"` to root `pyproject.toml` and sync `.venv`**

1. In `pyproject.toml` `[dependency-groups].dev`, change `"tradex-duckdb"` to `"tradex-duckdb[mcp]"`.
2. Run: `uv sync`
3. Verify import: `.venv/bin/python -c "import mcp, duck_analytics.mcp.server as s; print(sorted(t.name for t in s.mcp._tool_manager.list_tools()))"`
Expected: Prints the 9 tool names `['date_range', 'find_similar_patterns', 'list_symbols', 'query', 'resample', 'run_breadth', 'run_rs_score', 'run_screener', 'schema']`.

- [ ] **Step 2: Write tests in `services/duckdb-analytics/tests/test_mcp_server.py`**

Using the existing `service` and `catalog` fixtures (and resetting `set_service(None, None)` in `finally`):
1. `test_mcp_server_registers_all_nine_tools`: asserts `{t.name for t in mcp._tool_manager.list_tools()} == {"query", "schema", "list_symbols", "date_range", "resample", "run_screener", "run_breadth", "run_rs_score", "find_similar_patterns"}`.
2. `test_mcp_list_symbols_schema_and_date_range`: calls `list_symbols()`, `schema("ohlcv")`, `date_range("TCS")` and verifies JSON payloads contain `"TCS"`, expected columns, and non-null `start`/`end`.
3. `test_mcp_query_executes_select_and_blocks_mutations`: calls `query("SELECT symbol, count(*) AS n FROM ohlcv WHERE symbol='TCS' GROUP BY symbol")` (succeeds with `row_count == 1`) and `query("DROP VIEW ohlcv")` (returns `{"error": ...}`).
4. `test_mcp_resample_and_breadth`: calls `resample("5m", ...)` and `run_breadth(as_of=...)` and checks JSON `columns` and `point_in_time_safe is True` for breadth.

- [ ] **Step 3: Sync stale tool lists in `services/duckdb-analytics/src/duck_analytics/mcp/server.py` and `services/duckdb-analytics/README.md`**

Update the docstring table in `server.py:8-18` and the Markdown table in `README.md:53-62` to list the actual 9 tools (`query`, `schema`, `list_symbols`, `date_range`, `resample`, `run_screener`, `run_breadth`, `run_rs_score`, `find_similar_patterns`), removing the obsolete `scan_technical` / `scan_volume` / `scan_gap_vol` names.

- [ ] **Step 4: Run the full `duckdb-analytics` test suite**

Run: `.venv/bin/python -m pytest services/duckdb-analytics/tests -q`
Expected: All existing tests + new `test_mcp_server.py` PASS.

- [ ] **Step 5: Commit**

```bash
git add pyproject.toml uv.lock services/duckdb-analytics/src/duck_analytics/mcp/server.py services/duckdb-analytics/README.md services/duckdb-analytics/tests/test_mcp_server.py
git commit -m "feat(duckdb-analytics): enable mcp extra in workspace, sync docs, and test FastMCP server"
```

---

### Task 5: Repo-Root `.mcp.json` Registration & Full Verification

**Files:**
- Create: `.mcp.json`

**Interfaces:**
- Consumes: `.venv/bin/tradex-agent` (Task 3) and `.venv/bin/python -m duck_analytics.mcp.server` (Task 4).
- Produces: project-level MCP configuration picked up automatically by Claude Code and standard MCP clients.

- [ ] **Step 1: Create `.mcp.json` at repo root**

```json
{
  "mcpServers": {
    "tradex": {
      "command": ".venv/bin/tradex-agent",
      "args": [],
      "env": {
        "TRADEX_API_URL": "http://127.0.0.1:8000"
      }
    },
    "duck-analytics": {
      "command": ".venv/bin/python",
      "args": ["-m", "duck_analytics.mcp.server"],
      "env": {
        "PYTHONPATH": "services/duckdb-analytics/src"
      }
    }
  }
}
```

- [ ] **Step 2: Validate `.mcp.json` JSON syntax and live stdio startup for both servers**

Run:
1. `.venv/bin/python -c "import json; d=json.load(open('.mcp.json')); assert set(d['mcpServers']) == {'tradex', 'duck-analytics'}"`
2. `printf '{"jsonrpc":"2.0","id":1,"method":"initialize"}\n{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"query_datalake_sql","arguments":{"sql":"SELECT symbol, count(*) AS n FROM ohlcv GROUP BY symbol LIMIT 1","symbols":["RELIANCE"]}}}\n' | .venv/bin/tradex-agent`
3. `PYTHONPATH=services/duckdb-analytics/src .venv/bin/python -c "import duck_analytics.mcp.server as s; print(len(s.mcp._tool_manager.list_tools()))"`
Expected: Valid JSON; `tradex-agent` returns `RELIANCE` row count from DuckDB; `duck-analytics` reports `9`.

- [ ] **Step 3: Run full quality gates (pytest, import-linter, ruff)**

Run:
1. `.venv/bin/python -m pytest interfaces/tests/test_agent_server.py interfaces/tests/test_agent_safety.py interfaces/tests/test_mcp_route.py interfaces/tests/test_agent_bridge.py interfaces/tests/test_schema_snapshot_matches.py interfaces/tests/agent/ services/duckdb-analytics/tests/ tests/test_removed_surfaces.py -q`
2. `.venv/bin/lint-imports`
3. `.venv/bin/ruff check agent/src/tradex_agent interfaces/src/tradex_interfaces/routes/mcp.py interfaces/src/tradex_interfaces/agent_bridge.py interfaces/tests/test_mcp_route.py interfaces/tests/test_agent_bridge.py services/duckdb-analytics/src/duck_analytics/mcp/server.py services/duckdb-analytics/tests/test_mcp_server.py`
Expected: All PASS with zero errors.

- [ ] **Step 4: Commit**

```bash
git add .mcp.json
git commit -m "chore(mcp): register tradex and duck-analytics MCP servers in .mcp.json"
```
