# 0007 flows: vibe trading request flows

Companion to [index.md](index.md). Legend: **[S]** stored write, **[C]** computed value, **[E]** external call. Browsers call only the Node layer on 3090. Unknown values render as unknown, never as invented numbers.

## A1. Page data load (the pattern every page follows)

```mermaid
sequenceDiagram
    participant BR as Browser page
    participant BFF as Node :3090 route
    participant GW as Gateway :8100
    participant CORE as Core :8000

    BR->>BFF: GET route (lib/api.ts)
    alt live feed surface
        BFF->>GW: batch or single call [E]
    else lake surface
        BFF->>CORE: history, compute, scanner, lake query [E]
    end
    BFF->>BFF: shape, provenance, budgets [C]
    BFF-->>BR: payload with source + session day or unknown
```

1. Page mounts, calls one `api.*` method, shows skeleton. AbortController cancels stale requests on query change (pattern proven in Correlation page tests).
2. **[E]** The route picks exactly one plane per value: gateway for live, core for lake and quant. The DuckDB bridge is the transitional exception for lake SQL and screener commands until blueprint P1 retires it behind the core route.
3. **[C]** Shaping adds source labels and session days. Budgets race the slow leg (series 1500 ms pattern) and late answers warm caches instead of blocking the page.
4. Failure: plane down means unknown fields with the unavailable marker. Synthetic series exist only inside seeded demo runs, labelled demo.

## A2. Agent chat turn with tool loop and SSE

```mermaid
sequenceDiagram
    participant BR as Browser agent page
    participant BFF as Node sessions + orchestrator
    participant LLM as OpenRouter or Gemini
    participant GW as Gateway / Core / Lake

    BR->>BFF: POST /auth/sse-ticket
    BFF-->>BR: ticket
    BR->>BFF: GET /sessions/:sid/events (ticket)
    BR->>BFF: POST /sessions/:sid/messages
    BFF->>LLM: streaming completion [E]
    loop up to 6 steps
        LLM-->>BFF: tool calls (delta parsed)
        BFF->>GW: execute read tool [E]
        BFF-->>BR: SSE tool trail events
        BFF->>LLM: tool results
    end
    BFF-->>BR: final message, usage counters
    Note over BFF: session + messages persisted per blueprint P3 [S]
```

Steps:

1. **[E]** SSE ticket first, then event stream attach, then message post. Cancellation is a separate route and stops the run loop.
2. **[C]** The orchestrator streams tokens, accumulates tool call deltas, executes tools server side, and feeds results back within the step bound. Tool trail entries stream to the browser so the swarm and mandate cards render progress, not only the final answer.
3. **[C]** OpenUI blocks in the reply render through the spec 0005 widget library. Widgets fetch their own data through BFF reads and never trust model invented numbers.
4. **[S]** After P3: session, messages, goal, and evidence records persist in the core agent store. Today they live in Maps and vanish on restart.
5. Provider choice (OpenRouter or Gemini direct) comes from LLM settings. Today settings are in memory; after P3 they persist with the same store pattern as sessions.

## A3. Swarm run

1. Presets list from the server (static preset definitions today).
2. **[S]** Run creation stores preset name plus user variables. Steps (max 4) run agent turns per preset stage, streaming progress on the swarm SSE route.
3. Each stage uses the same tool registry and safety classes as chat. A stage that proposes an order follows A6, never a direct submit.
4. Cancel and retry routes exist today. After P3 the run record survives restart and a retry resumes from stored stage state instead of losing the run.

## A4. Backtest run, today and after relocation

Today:

1. Browser posts to `/api/backtest/simulate` or the agent calls `run_backtest`.
2. **[C]** The TypeScript engine simulates SMA, RSI, or Bollinger rules over `loadMarketSeries` daily bars (synthetic fallback allowed here, which is how seeded demo runs always succeed).
3. **[S]** The run lands in an in memory Map. `ensureSeededRuns` regenerates demo runs at every boot. Restart loses user runs.

After blueprint P2:

1. Same routes and tool name. The BFF forwards symbol, window, strategy params to core backtest.
2. **[C]** Core engine computes metrics with fees, slippage model, and corporate actions over lake bars.
3. **[S]** Run record persists in the core runs store. Seeded demo runs are labelled demo in the list response.

## A5. Lake query: bridge today, core route after P1

Today:

1. Agent tool (`query_datalake_sql`, `screen_universe_momentum`, `get_market_breadth`, `sync_datalake_gaps`) or a page route calls a `duckdbService` function. **[E process spawn]**
2. Node spawns `.venv/bin/python scripts/duckdb_bridge.py <command> --args-json ...` with a 45 to 90 second timeout, parses the last JSON line.
3. The bridge builds the guardrailed query service over `data/ohlcv` parquet (hive partitioned), applies limits, and for gap sync calls sync service logic. Momentum and breadth tools may first trigger background gap sync under a 15 minute cooldown tracked in Node memory.
4. SQL from the agent is restricted to SELECT or WITH by the query service guardrails. The screen and breadth commands are fixed SQL shapes in the bridge, not agent written SQL.

After P1:

1. Same BFF functions, same bridge command names become core route names. The core app hosts the query service in process.
2. Spawn latency and per call interpreter startup disappear. The bridge script stays one release as fallback behind a config flag, then deletes.

## A6. Order proposal and confirm (shared by chat and Intraday Edge)

```mermaid
sequenceDiagram
    participant SRC as Chat tool or Intraday Edge
    participant BFF as Node proposal store
    participant CORE as Core orders

    SRC->>BFF: propose (tool call or page action)
    BFF->>BFF: validate gates, pair rule, cooldown [C]
    BFF-->>SRC: token + summary + expiry
    SRC->>BFF: confirm {token}
    BFF->>CORE: POST /orders/bracket + Idempotency-Key [E]
    alt receipt
        CORE-->>BFF: order id + status
        BFF-->>SRC: receipt, proposal consumed
    else refusal
        CORE-->>BFF: reason (session, capability, risk)
        BFF-->>SRC: reason verbatim, nothing submitted
    end
```

Today: the propose half exists (`propose_order` tool, pending token lookup, mandate cards). The confirm half does not: no route calls core orders from this app (verified by grep). Blueprint P4 builds the confirm leg once, shared by both surfaces, with single use tokens and the idempotency key minted at propose time.

## A7. Boot sequence

1. Stack script starts gateway, waits for gateway health, starts core, waits for core ready, starts this app (tsx dev or dist prod), waits for `/api/health` three plane ok.
2. App boot seeds demo runs (today) and, after P3, loads caches from core stores instead of seeds.
3. `PORT` env selects the app port (3090 in the running deployment, 3000 default in code; blueprint AC-10 documents it). Vite middleware serves the SPA in dev; dist serves in prod mode.

## A8. Live ticks relay (target, blueprint P5)

```mermaid
sequenceDiagram
    participant BR as Browser pages
    participant RELAY as Node /ws/ticks
    participant GW as Gateway /v1/stream

    BR->>RELAY: subscribe {instruments, mode}
    alt first subscriber for an instrument
        RELAY->>GW: open upstream stream [E]
    end
    GW-->>RELAY: ticks and depth frames
    RELAY-->>BR: fan out to subscribers
    BR->>RELAY: unsubscribe
    alt last subscriber leaves
        RELAY->>GW: close upstream stream
    end
```

Rules: ref counting per instrument, one upstream connection per instrument set, token stays on the server, slow clients drop frames instead of blocking the relay. Pages that cannot use the relay (core not booted, relay absent) fall back to the A1 pattern with stale markers.
