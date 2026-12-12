# W4D — One agent runtime in Python (wave 4a)

Consolidated from: master plan §0.5, §2, §4, §5 (W4D); `corrections.md` Part 1 (SQL guard row, "W4D T2 (sized)", D1, D5) and Part 2 (R2–R4, D8, D10, "Numbering and names fixed"); `review.md` A–D; `verify/node-backend.md`, `verify/routes-node.md`, `verify/interfaces.md`, `verify/routes-python.md`, `verify/data-gateway.md`; `file-manifest.csv`. Later source wins. `I/` = `interfaces/src/tradex_interfaces/`. `BE/` = `vibe-trading/backend/`.

## 1. Goal and wave

The Python agent under `I/agent/` becomes the only agent runtime. It gains the Node agent tools that survive, typed tool arguments, a SQL guard that uses DuckDB's own parser, one model port and a store for provider keys, so the Node agent can be deleted in 4c.

- **Wave:** 4a. **Depends on:** W3A (application services and drivers), W4B (`desk.propose`, merged first), W3B T10 (core market routes), W1E (wave-1 edits to `agent/tools.py` and `routes/agent.py`).
- **Merge order in 4a:** W4C, W4B, **W4D**, W4A. W4D merges before W4A so the agent response models exist when W4A snapshots the schema.
- **Live trading (R6):** core live at a tag; Node desk paper-only. The agent has no tool that confirms or arms.

## 2. Files

38 manifest rows, all modify.

| Directory | Rows | Owners |
|---|---|---|
| `I/agent/` | 14 | W4D alone on 13; `tools.py` is W1E then W4D |
| `I/routes/` | 1 (`agent.py`) | W1E then W4D |
| `services/duckdb-analytics/` root | 2 (`README.md`, `pyproject.toml`) | W4D |
| `services/duckdb-analytics/src/duck_analytics/` | 13 (incl. `mcp/`) | W4D |
| `services/duckdb-analytics/tests/` | 8 | W4D |

Listed individually:

- **shared, W1E (wave 1) then W4D:** `I/agent/tools.py`, `I/routes/agent.py`.
- No delete, no move, no manifest note on any W4D row.

New directories: none granted. New files (response models, key store) go inside `I/agent/` or `duck_analytics/`.

Not owned, do not edit: `interfaces/tests/agent/*` (8), `interfaces/tests/agent_evals/*` (2) and `interfaces/tests/test_agent_{llm,safety,schemas,server,tools}.py` (5) are W1E then W4A; `I/routes/lake_query.py` (W4A), the only caller of the DuckDB service; `I/fastapi_app.py` (INT); `BE/**` (read-only source until W4F); `vibe-trading/shared/openuiSpec.ts` (W4A then W4E).

## 3. Consumes / Produces

**Consumes**
- The Python loop `run_turn` in `agent/loop.py`, called from `routes/agent.py:297`; the tool dispatcher in `agent/server.py`; today's four tools `backtest`, `list_strategies`, `market_history`, `data_coverage` (`agent/schemas.py:285-363`).
- `propose(candidate_id: str) -> Proposal` from `tradex_application/desk` (W4B).
- The application services behind the core routes the tools call: lake routes at `routes/lake_query.py:2080,2089,2100,2126,2135`, market routes from W3B T10, the backtest driver (W3A), `runtime/broker_portfolio.py` (D4).
- `QueryService` in `services/duckdb-analytics`.

**Produces**
- A typed argument model per tool; an unknown key is rejected before any constructor runs.
- The ported tools in section 4, each calling the same application service as the REST route.
- The SQL check inside the DuckDB service.
- One model port in `agent/llm.py` over `llm_anthropic.py` and `llm_openai.py`; a rejected tool call is an error, never a silent model swap.
- A provider key store and the settings routes for it.
- Response models for every route in `routes/agent.py`, in a W4D file, for W4A's guard and snapshot.

## 4. Tasks

1. **Typed tool arguments.** One argument model per tool; unknown keys rejected before any constructor. Closes the free `config` dict (`agent/schemas.py:151-162`) reaching `BacktestEngine(**config)` (`agent/tools.py:130`). Files: `agent/schemas.py`, `agent/tools.py`, `agent/server.py`. Test: `test_tool_rejects_unknown_config_key`. [plan W4D T1]
2. **Port the surviving Node tools.** Per the inventory below: 15 port rows (14 after the 2026-12-12 decision to drop `sync_datalake_gaps`), 2 already exist, 1 dropped. Each tool calls an application service, never an engine, store or broker. `propose_order` calls `desk.propose` and has no confirming sibling. Files: `agent/tools.py`, `agent/schemas.py`, `agent/server.py`, `agent/prompt.py`. Test: none named in the sources for 4a (the named guards `test_every_tool_calls_an_application_service` and `test_agent_has_no_tool_that_confirms_or_arms` belong to the wave-6 tasks); proof is the tool registry matching the inventory. [plan W4D T2; corr "W4D T2 (sized)"; D1; Part 2 "one list: ports first"]
3. **SQL guard inside the service.** Parse each statement with DuckDB's own parser inside `services/duckdb-analytics`, replacing text matching. Test inputs: multi-statement, comment-hidden, file-function. Files: `duck_analytics/query.py`, `_sql.py`, `tests/test_query_guards.py`. Test: cases for those three input classes in `test_query_guards.py`; no test name is given in the sources. [plan W4D T3; corr "SQL guard (W4D T3)"]
4. **One model port and a provider key store.** Keep the two Python adapters behind one port; port the third provider only if it is used. A rejected tool call is an error. Add a store for provider API keys and the settings routes that replace Node routes #16–19 (`/settings/llm` get and put, model list, test). The model catalogue and choice are in `routes/agent.py:48-68,112-118`. Custom providers (#20–23) are dropped by D1. Files: `agent/llm.py`, `llm_anthropic.py`, `llm_openai.py`, `agent/store.py`, `routes/agent.py`. Test: none named. [plan W4D T4; D5; corr "W4D T2 (sized)"; `verify/routes-node.md` #16–19; node-backend gap 5]
5. **Missing session operations.** Add delete, rename, auto-title and cancel-run for agent sessions; the Python side has create, list, messages and events only. Files: `routes/agent.py`, `agent/store.py`, `agent/loop.py`. Test: none named. [`verify/routes-node.md` #72–74, #77; node-backend gap 7]
6. **Response models for the agent routes.** A typed response model for each of the 16 agent routes (all return bare dicts today), defined in a W4D file and applied in `routes/agent.py`. Test: W4A's `test_schema_snapshot_matches` and its no-bare-dict guard, run after W4D merges. [R2–R4 "W4A T1 on `routes/agent.py`"]
7. **Remove the direct engine construction.** `agent/tools.py:130` builds `BacktestEngine(` directly; after W3A it must call the backtest driver. Report when done so INT can delete the shim. Files: `agent/tools.py`. Test: none named; `test_tool_rejects_unknown_config_key` covers the same call path. [Part 2 shim rule]

### Node tool inventory (`BE/services/toolRegistry.ts`, 19 tools)

| Tool | Line | Fate | Reason / note |
|---|---|---|---|
| `search_instruments` | :347 | port | needs the core instrument service (W3B T10; core `/search`) |
| `get_quote` | :391 | port | core quote route |
| `get_history` | :434 | already in Python | `market_history` |
| `get_fundamentals` | :495 | port | service moves in W3B; core route from W3B T10 |
| `get_options_chain` | :518 | port | core chain route; Greeks from W4C |
| `get_futures_contracts` | :556 | port | core future-chain route |
| `get_market_overview` | :579 | port | D1 keeps market overview; its service has no named owner (open question 4) |
| `get_market_news` | :620 | port | D1 keeps news; service moves to `market_data/feed/news.py` in W3B |
| `get_portfolio` | :666 | port | `runtime/broker_portfolio.py` (D4), core portfolio routes |
| `get_system_health` | :692 | port | core health |
| `run_backtest` | :702 | already in Python | `backtest`; the Node version's own math is dropped (W4A T6) |
| `read_uploaded_file` | :745 | dropped | D1 drops uploads; no upload store exists in Python |
| `screen_universe_momentum` | :765 | port | core route `routes/lake_query.py:2100` |
| `get_market_breadth` | :812 | port | core route `:2089` |
| `query_datalake_sql` | :840 | port | core route `:2080`; guarded by task 3 |
| `run_intraday_screener` | :866 | port | core route `:2126` |
| `backtest_intraday_screener` | :892 | port | core route `:2135`; must use the driver once W4A T6 retires the SQL backtest |
| `sync_datalake_gaps` | :927 | OPEN | a write action; §0.5 allows the agent only `propose_*`, and no source decides (open question 1) |
| `propose_order` | :967 | port | calls `desk.propose`; cannot confirm |

The swarm runtime in `geminiAgent.ts:884-1151` is not ported (§0.5 "Not adding").

## 5. Shims and hand-off notes

- W4D moves no module and leaves no shim.
- It removes one use that a shim covers: `BacktestEngine(` at `agent/tools.py:130` (task 7).
- Tests W4D is expected to break and does not own: the 15 agent test files under `interfaces/tests/` listed in section 2. Typed arguments (task 1), response models (task 6) and the model port (task 4) change what they assert. Report each broken test with the reason; W4A or INT fixes it at the 4a merge.
- `duck_analytics/testing.py:66` writes parquet inside `src/` and breaks W1B's single-writer guard as written; `duck_analytics/config.py:32` resolves the lake root at import. Both are W4D files that W1B needed in wave 1. Report their state at hand-off.
- Hand to W4E: the final tool list, the settings and session routes, and the answer to open question 3. Hand to W4F: the list of Node agent files with nothing left to port.

## 6. Findings in this area

| Finding | Disposition |
|---|---|
| Review A issue 10: backtest without costs needs `agent/schemas.py`, which W1E did not own | task 1 (W4D owns the file in 4a); the wave-1 half is W1E's |
| Review B interfaces, duckdb: an in-memory DuckDB cannot be read-only; the equivalent lock (external access off, configuration locked) is not in the reworded task | OPEN (question 2) |
| Review B interfaces, duckdb: `lake_query.py` runs its own SQL beside the service | INT at merge: the file is W4A's; W4D reports it |
| Review B interfaces conflict 7: agent SSE is a second stream outside the envelope | OPEN (question 3) |
| Review B interfaces E2: agent tests owned by W1E/W4A, needed by W4D | INT at merge (hand-off list, section 5); ownership itself is open question 5 |
| Review B interfaces C1: W4D needs `routes/agent.py` | fixed in the manifest (W1E then W4D); tasks 4–6 |
| Review B interfaces C2: W1E needed `agent/schemas.py` and `agent/server.py` in wave 1 | wave-1 matter for W1E and INT; W4D inherits whatever landed |
| Review B interfaces C11: task 3 vs the SQL in `lake_query.py` | INT at merge (same as above) |
| Review B node gap 5: provider keys have no store | task 4; location is open question 6 |
| Review B node gap 6: which of the 17 tools survive; `sync_datalake_gaps` is a write tool | task 2 inventory; OPEN for `sync_datalake_gaps` (question 1) |
| Review B node gap 7: sessions are two stores; four operations missing; migrate or start empty | task 5 for the operations; OPEN for migration (question 7) |
| Review B node gap 8: run-page endpoints `/code`, `/pine` and others | dropped: §0.5 allows no generated code; W4E removes the tabs |
| Review B node: `GET /api/reports/:id` has no route (`routes/agent.py` has list and create only) | W4E task 2 decides repoint or delete; if a route is wanted it is W4D's file: INT at merge |
| Review C3: W4A T1 assigned to `routes/agent.py` | task 6 (R2–R4) |
| Review C5: same-wave dependency W4B to W4D not in the graph | fixed by the 4a merge order |
| Review C7: W4D T4 defined twice; T2 and T5 are different tool sets | fixed in Part 2: one T4 (task 4); one list, ports now, plan tools in wave 6 |
| Review D7: auth dependencies stripped before the loopback assert | dropped: D10 leaves auth in place; W4D does not touch the router-level auth |
| Review F: the AI tier is new product | wave 6 (D8) |
| Review F: drop D1 ports | dropped: owner kept D1; W4D's share is the tools that read ported services |
| `verify/interfaces.md` duckdb: a second MCP server (`duck_analytics/mcp/server.py`) beside `agent/server.py` | OPEN (question 8) |
| `verify/data-gateway.md`: `duck_analytics/testing.py:66` and `config.py:32` | INT at merge; reported in section 5 |
| `verify/node-backend.md` shared types: `openuiSpec.ts` is agent prompt content | OPEN, raised in W4E question 6 |
| `verify/node-backend.md` item 22: the `report_worthy` rule has no named home | W4A T5 (moves with the results-by-run route); not W4D |
| `verify/routes-node.md` #6–11: research artifacts sit on the generic entity routes in `routes/agent.py` | OPEN (question 4) |
| `verify/routes-python.md`: all agent routes return bare dicts | task 6 |

## 7. Out of scope / moved elsewhere

- Wave 6 (D8): tools over the plan (`list_components`, `data_coverage`, `draft_plan`, `validate_plan`, `run_screen`, `run_backtest`, `run_walk_forward`, `compare_runs`, `explain_trade`) with `test_every_tool_calls_an_application_service`; ladder events and gates with `test_agent_has_no_tool_that_confirms_or_arms`; recorded-conversation tests. These were plan §0.5 W4D T5, T6, T7.
- The ladder's journal events (`PlanPromotionRequested`, `PlanPromotionConfirmed`, proposal events) are declared by W2A in wave 2a.
- Dropped by D1: custom providers (#20–23), session goals (#79–83), uploads (#68–69), scheduled runs, pixel office. Dropped by §0.5: swarm.
- Removing auth dependencies from `routes/agent.py`: dropped (D10).
- Deleting the Node agent files: W4F.
- UI for settings, sessions and chat: W4E.

## 8. Gate to hand off

- `test_tool_rejects_unknown_config_key` passes; the three SQL input classes are rejected by the service's own tests.
- The tool registry equals the inventory: no confirm tool, no arm tool, no swarm tool; `propose_order` resolves to `desk.propose`.
- Every route in `routes/agent.py` has a response model; W4A's snapshot runs over them.
- `check_ownership.py W4D <base>`, `lint-imports` (no tool imports an engine, store or broker module), ratchets not raised, owned tests and `tests/golden` pass.
- Hand-off lists the broken agent tests, new files, and each open question still open.

## 9. Open questions

1. **`sync_datalake_gaps`.** Port it as a write tool, port it as a request a person confirms, or drop it? Corrections size the port at 17 tools; §0.5 lets the agent only propose.
2. **SQL connection lock-down.** The reworded task says "parse with DuckDB's own parser". The review says parsing needs external access off and configuration locked as well. Is that inside task 3?
3. **Agent event transport.** SSE per session stays, or agent events ride the W3D envelope? W4E task 1 depends on the answer.
4. **Homes for two D1 ports that touch the agent.** Market overview has no service owner, so `get_market_overview` cannot be ported until one exists. Research artifacts (#6–11) are stored through the generic entity routes in `routes/agent.py` (a W4D file), while the port is listed under W4A T8; the compare and export logic has no owner.
5. **Agent test ownership.** The 15 agent test files are W1E then W4A. Either add W4D to those rows or accept that W4A/INT repair them at the merge.
6. **Provider key store location.** Node keeps keys in the generic entity store under kind `settings`. No source names the Python location or how secrets are protected.
7. **Chat history at cut-over.** Node chats are `chat_session` entities; Python sessions are separate tables. Migrate or start empty?
8. **Two MCP servers.** `agent/server.py` and `duck_analytics/mcp/server.py` both exist. "One agent runtime" does not say which stays.

## 10. Decisions (2026-12-12)

The owner answered the three questions that change what gets built. The other five were settled against the tree, because the code had already answered them.

| # | Decision | Basis |
|---|---|---|
| 1 | **Drop `sync_datalake_gaps`.** The agent never writes to the lake; operators run `tradex sync`. The 15 port rows are unaffected: `sync_datalake_gaps` was the OPEN row, not a port row. | Owner. §0.5 lets the agent only `propose_*`. |
| 2 | **Task 3 is the lock.** `duck_analytics/_sql.check_read_only` parses with DuckDB's own parser on a private connection, and rejects multi-statement input, file table functions, `SET`/`PRAGMA`, `getenv` and `current_setting`. External access must stay on: the views read parquet. The parser plus the two allowlisted views are therefore the guard. | Landed before this note; `_sql.py`, `catalog.py` |
| 3 | **SSE stays.** ``GET /sessions/{id}/events`` replays; the turn stream is the transcript. No second copy on `/ws/stream` now, so there is one writer. ``agent/events.py`` already documents this intent. | `events.py:42-44`, `routes/agent.py:458` |
| 4 | **Every ported tool has a home.** `get_market_overview` → `tradex_application.market_overview`; `get_portfolio` → `runtime/broker_portfolio.py`; `get_market_news` → `tradex_market_data.news.NewsService`; `get_system_health` → `interfaces/_helpers.readiness`. Research artifacts already have routes (`routes/artifacts.py`, `routes/research.py`). | Tree |
| 5 | **W4D owns the agent tests it breaks.** Add W4D to those test rows; INT is not the repair path. | Plan bookkeeping |
| 6 | **Keys stay in `agent_provider_keys`, plaintext at `0o600`.** The existing `shortcut:` comment records the limit. | Owner |
| 7 | **Chat history starts empty.** Node `chat_session` rows are not migrated; they stay in the Node database until W4F deletes it. | Owner |
| 8 | **Keep both MCP servers.** `agent/server.py` is the agent's read-only tool surface; `duck_analytics/mcp/server.py` is a separate analytics surface. The agent reaches the same code through `query_datalake_sql`, not through the second server. | Tree |

**Task state at this note:** T1–T7 are done.

T6 is done for every non-streaming route (14 typed responses in `agent/responses.py`; the rest return `None` or a stream).

**T2 landed 2026-12-12.** All fifteen port rows exist: `search_instruments`, `get_quote`, `get_fundamentals`, `get_options_chain`, `get_futures_contracts`, `get_market_overview`, `get_market_news`, `get_portfolio`, `get_system_health`, `screen_universe_momentum`, `get_market_breadth`, `query_datalake_sql`, `run_intraday_screener`, `backtest_intraday_screener`, `propose_order`. The registry holds 19 tools and the three tables agree: `ALLOWED_TOOL_NAMES`, `TOOL_ARG_MODELS` and `TOOL_DISPATCH` are the same set (`interfaces/tests/agent/test_tool_registry.py`). `propose_order` calls `desk.propose` and has no confirming sibling; no tool name is order-capable.

How the tools reach their services: `agent/services.py` holds the graph the app owns (`directory`, `quotes`, `chains`, `news`, `portfolio`, `fundamentals`, the bound `Desk`, the session), and `routes/agent.py` binds it from `app.state` at the start of each turn. The four lake tools call `routes/lake_query`'s own functions, so the tool and the route run one implementation. A tool that needs a service the process does not have raises a stated error instead of building a second, half-wired app — which is what the standalone MCP stdio server gets for those tools. The two screener tools pass the route's request body shape, defaults included, so a filter default cannot diverge.

**Live check (2026-12-12, Dhan).** Against a connected Dhan adapter over the app's own compat service graph: `get_quote` returned `NSE:RELIANCE` at 1284.7 from `dhan`/`rest`; `get_options_chain` returned the `IDX:NIFTY` chain (expiry 2026-12-15, 18 expiries, CE/PE legs) and the `NSE:RELIANCE` chain; `get_futures_contracts` returned three NIFTY contracts with lot 65; `get_portfolio` returned the Dhan account block. Two findings: (a) an index is listed as `IDX:NIFTY`, not `NSE:NIFTY`, so the quote, chain and futures tools retry an unknown `EXCHANGE:SYMBOL` as `IDX:SYMBOL` — without that, asking for "NIFTY" got "unknown instrument"; (b) the Dhan adapter has no news capability, so `get_market_news` answers "capability not supported by broker" on a Dhan-only process. The same call against Upstox returned RELIANCE headlines. Decision (2026-12-12): news stays Upstox-only. Dhan **does** expose `POST /v2/data/newsheadline` (live spec `https://api.dhan.co/v2/v3/api-docs`, items carry title, text, sentiment, date), but Dhan answered `DH-902 "This API requires a Pro Traders plan. Current plan: Data APIs Plan"` when called through the adapter's HTTP client with this account's token, and the official SDK ships the method only in the v2.4.0rc1 pre-release. Revisit if the Pro plan is bought and a link field exists. A `tradex serve` boot in live mode could not be used for this check: the cold-start guard refuses without a proven tape, and the tape probe found no bars because the market was closed.

The two screener tools pass the route's request body shape, defaults included, so a filter default cannot diverge.
