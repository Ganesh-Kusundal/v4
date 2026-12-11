#!/usr/bin/env python3
"""Build the HTML report from out/*.json plus the traced flows. Usage: build_report.py <out_dir> <report.html>"""
import html, json, os, sys

OUT, DEST = sys.argv[1], sys.argv[2]
M = json.load(open(os.path.join(OUT, "measure.json")))
EDGES = json.load(open(os.path.join(OUT, "import_edges.json")))
esc = html.escape


def table(head, rows, cls=""):
    h = "".join(f"<th>{c}</th>" for c in head)
    b = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return f'<div class="tw"><table class="{cls}"><thead><tr>{h}</tr></thead><tbody>{b}</tbody></table></div>'


def c(s):
    return f"<code>{esc(s)}</code>"


def tag(kind):
    return f'<span class="tag {kind.lower()}">{kind}</span>'


MEAS, INF = tag("Measured"), tag("Inferred")


# ---------------------------------------------------------------- sequence diagrams
def seq(actors, msgs, title):
    colw, top, rowh = 150, 54, 34
    w = colw * len(actors) + 20
    h = top + rowh * len(msgs) + 24
    x = lambda i: 10 + colw * i + colw // 2
    o = [f'<svg viewBox="0 0 {w} {h}" role="img" aria-label="{esc(title)}" class="seq">']
    for i, a in enumerate(actors):
        o.append(f'<rect x="{x(i)-62}" y="8" width="124" height="30" rx="6" class="actor"/>'
                 f'<text x="{x(i)}" y="28" text-anchor="middle" class="at">{esc(a)}</text>'
                 f'<line x1="{x(i)}" y1="38" x2="{x(i)}" y2="{h-8}" class="life"/>')
    for n, m in enumerate(msgs, 1):
        a, b, text = m[0], m[1], m[2]
        weak = len(m) > 3 and m[3]
        y = top + rowh * (n - 1) + 16
        cls = "msg weak" if weak else "msg"
        if a == b:
            o.append(f'<path d="M{x(a)} {y-6} h34 v14 h-28" class="{cls}" fill="none" marker-end="url(#ah{"w" if weak else ""})"/>')
            tx, anchor = x(a) + 40, "start"
        else:
            x1, x2 = x(a), x(b) + (-6 if b > a else 6)
            o.append(f'<line x1="{x1}" y1="{y}" x2="{x2}" y2="{y}" class="{cls}" marker-end="url(#ah{"w" if weak else ""})"/>')
            tx, anchor = (x(a) + x(b)) / 2, "middle"
        o.append(f'<text x="{tx}" y="{y-6}" text-anchor="{anchor}" class="mt{" wk" if weak else ""}">{n}. {esc(text)}{" ⚠" if weak else ""}</text>')
    o.append("</svg>")
    return "".join(o)


def flow(fid, title, actors, steps, note=""):
    """steps: (from, to, short label, ref, weak text or '')"""
    svg = seq(actors, [(s[0], s[1], s[2], bool(s[4])) for s in steps], title)
    rows = [(n, esc(s[2]), c(s[3]), (f'<span class="wk">⚠ {s[4]}</span>' if s[4] else "")) for n, s in enumerate(steps, 1)]
    nweak = sum(1 for s in steps if s[4])
    return (f'<h3 id="{fid}">{title}</h3><div class="dia">{svg}</div>'
            f'<p class="cap">{len(steps)} hops, {nweak} with a weak point (⚠). {INF} — traced by reading the code at the cited lines. {note}</p>'
            f'<details><summary>Hop table with file:line and weak points</summary>'
            + table(["#", "Hop", "Proof (file:line)", "Weak point"], rows) + "</details>")


I, G, R, E, B, MD, X = ("interfaces/src/tradex_interfaces/", "gateway/src/tradex_gateway/", "runtime/src/tradex_runtime/",
                        "execution/src/tradex_execution/", "brokers/src/tradex_brokers/", "market_data/src/tradex_market_data/", "vibe-trading/")

F1 = flow("f1", "Flow 1 — A bracket order crosses three services and passes three separate auth checks",
          ["UI", "BFF (Node)", "Core API", "Engine", "Broker", "Stores"], [
    (0, 1, "POST propose", X + "frontend/lib/intradayEdge.ts:550-565", "Raw fetch with no auth header; 12 such fetches in this file (measured)"),
    (1, 1, "auth middleware", X + "backend/app.ts:38-74", "No token configured → any loopback caller passes (app.ts:59-64)"),
    (1, 1, "gates + sizing in TS", X + "backend/services/intradayEdge.ts:1948-2016", "State is client-writable (backend/routes/intradayRoutes.ts:53-60); demo scenario is the default state (intradayEdge.ts:1417)"),
    (1, 5, "store proposal (file)", X + "backend/services/orderProposals.ts:119-144", "File-write error swallowed (orderProposals.ts:68-70); live copy is an in-memory Map (:44)"),
    (0, 1, "POST confirm", X + "backend/routes/intradayRoutes.ts:208-223", "No gate or price recheck at confirm (intradayEdge.ts:2025-2030); a second confirm route exists (backend/routes/workspaceRoutes.ts:78-96)"),
    (1, 2, "POST /orders/bracket", X + "backend/services/coreClient.ts:1037-1076", ""),
    (2, 2, "rate-limit, auth, CSRF, audit", I + "routes/orders.py:392-398; " + I + "auth/deps.py:93-129", "Auth passes when no API key is configured (auth/deps.py:128-129); audit is a log line only (orders.py:359-375)"),
    (2, 3, "engine.submit", "application/src/tradex_application/orders.py:254-268; " + E + "engine.py:1588-1617", ""),
    (3, 3, "kill switch, feed, idempotency, risk", E + "engine.py:683-765", "Kill switch is process memory (execution/src/tradex_execution/kill_switch.py:90)"),
    (3, 5, "append BrokerOrderRequested", E + "engine.py:874-886; " + E + "sqlite_event_store.py:938", "No event store by default outside live (engine.py:413-414); append failure logs and continues (engine.py:417-429)"),
    (3, 4, "submit_order", E + "fill_sources.py:350-413; " + B + "common/base.py:580", ""),
    (3, 5, "append OrderPlaced + ack", E + "engine.py:1009-1034", ""),
    (2, 1, "receipt / error", I + "routes/orders.py:254-275", "Bracket route does not map idempotency-key reuse; falls to a generic 500 (orders.py:265-275)"),
    (1, 0, "accepted / 202 uncertain", X + "backend/services/intradayEdge.ts:2032-2074", ""),
])

F2 = flow("f2", "Flow 2 — A live tick reaches the UI through the gateway; the core API runs a second feed stack",
          ["Broker WS", "Gateway", "BFF relay", "UI", "Core API feed"], [
    (3, 2, "WS /ws/ticks", X + "frontend/hooks/useLiveQuotes.ts:146-155", ""),
    (2, 2, "own upgrade auth", X + "backend/services/wsTickRelay.ts:303-328", "Outside the Express auth middleware; separate check"),
    (2, 1, "WS /v1/stream", X + "backend/services/wsTickRelay.ts:32-35", ""),
    (1, 1, "own WS key check", G + "routes/stream.py:85-90", "HTTP guard does not cover the socket; no consumer rate limit on it"),
    (1, 1, "subscribe, choose broker", G + "live.py:406-463; " + G + "live.py:769-793", "Broker choice is an env setting (gateway/src/tradex_gateway/config.py:117)"),
    (1, 0, "subscribe_quotes", G + "live.py:187-208; " + B + "dhan/adapter.py:281-285", "Returns None with no error when no socket backend is bound; socket-cap refusal only bumps a counter (live.py:193-195)"),
    (0, 1, "tick frame", B + "dhan/ws_streams.py:378-397; " + B + "dhan/ws_streams.py:424-445", "Handler and receive errors are logged and dropped (ws_streams.py:383-397, 443-445)"),
    (1, 1, "fan-out to clients", G + "live.py:507-546; " + G + "live.py:586-675", ""),
    (1, 2, "frame", G + "routes/stream.py:109-164", ""),
    (2, 3, "frame", X + "backend/services/wsTickRelay.ts:59-347", ""),
    (0, 4, "same broker, second stack", R + "market_feed.py:351-405; reactive/src/tradex_reactive/bus.py:256-362; " + I + "routes/stream.py:459-469", "Parallel implementation: two classes named FeedSupervisor (runtime/.../feed_supervisor.py:40, gateway/.../feed_supervisor.py:30)"),
])

F3 = flow("f3", "Flow 3 — A chat message lets the model write SQL and order arguments; the limits are prompt text and a lexical filter",
          ["UI", "BFF agent", "Model API", "BFF tools", "Core API"], [
    (0, 1, "POST message", X + "frontend/pages/Agent.tsx:1421; " + X + "backend/routes/sessionRoutes.ts:97-101", ""),
    (1, 1, "build system prompt", X + "backend/services/geminiAgent.ts:242-260", "The no-order and grounding rules exist only as prompt text (geminiAgent.ts:250-256)"),
    (1, 2, "stream completion + tools", X + "backend/services/openrouter.ts:333-389", "Model silently swapped, or tools stripped, when the model rejects tools (openrouter.ts:362-384); second provider path sends no tools (geminiAgent.ts:759-763)"),
    (2, 1, "tool call", X + "backend/services/geminiAgent.ts:590", "Which tool runs, and with what arguments, is the model's choice"),
    (1, 3, "executeAgentTool", X + "backend/services/toolRegistry.ts:1129-1154", "Tool exception returned to the model as data (toolRegistry.ts:1150-1153)"),
    (3, 4, "model-written SQL", X + "backend/services/toolRegistry.ts:840-862; " + X + "backend/services/coreClient.ts:487-512", "Model-written query; prompt names table and columns (toolRegistry.ts:842-847)"),
    (4, 4, "lexical SQL guard", "services/duckdb-analytics/src/duck_analytics/query.py:253-278", "Tokenizer + keyword denylist + table allowlist, not a parser"),
    (3, 3, "propose_order", X + "backend/services/toolRegistry.ts:967-1045", "Model-chosen instrument, size and price with no size gate (toolRegistry.ts:991-1002); human confirm still required to submit"),
    (1, 0, "SSE events", X + "backend/services/geminiAgent.ts:194-203", ""),
    (1, 4, "persist session (entity PUT)", X + "backend/services/entityPersistence.ts:105-112; " + X + "backend/services/coreClient.ts:428", "Queue is process memory; overflow drops the oldest write (entityPersistence.ts:126-131); no core URL → writes dropped (:220-226)"),
], note="The core API holds a second, separate agent loop (" + c(I + "agent/loop.py:141") + ", " + c(I + "routes/agent.py:261-324") + ") with its own tool list.")

F4 = flow("f4", "Flow 4 — The datalake sync job takes a lock that most other writers of the same files do not take",
          ["CLI / route", "SyncService", "Fetcher", "Broker", "Parquet lake"], [
    (0, 1, "tradex sync + lake lock", I + "cli.py:513-530; " + MD + "sync_service.py:92-114", ""),
    (0, 1, "POST gap-sync (thread)", I + "routes/lake_query.py:2001-2040", "Second entry: daemon thread inside the API, no lake lock, job status in memory (lake_query.py:310-346)"),
    (1, 4, "scan for gaps", MD + "sync_service.py:211-227; " + MD + "gap_detector.py:201-238", ""),
    (1, 2, "fetch batch", MD + "sync_service.py:389-424; " + MD + "parallel_fetcher.py:233-318", "On budget expiry the batch thread is abandoned and symbols become 'skipped' (sync_service.py:319-324)"),
    (2, 3, "broker.history", MD + "parallel_fetcher.py:295", "Rate-gate timeout proceeds anyway (parallel_fetcher.py:222-227); errors folded into a string list (:302-305)"),
    (1, 1, "coverage check", MD + "sync_service.py:247-277", "Optional by flag (sync_service.py:437-445)"),
    (1, 4, "upsert partition", MD + "sync_service.py:463; " + MD + "parquet_storage.py:365-431", "Partition lock is per process (parquet_storage.py:154-157)"),
    (4, 4, "tmp → fsync → replace", MD + "parquet_storage.py:433-459", ""),
    (0, 4, "scripts write directly", "trading/scripts/clean_datalake.py:44; trading/scripts/rename_symbol.py:70; trading/scripts/backfill_parquet.py:322; scripts/backfill_gap.py:52", "Manual scripts; two write parquet in place without the storage module; none takes the lake lock"),
])


# ---------------------------------------------------------------- target flows
def tflow(title, actors, steps):
    svg = seq(actors, [(s[0], s[1], s[2], False) for s in steps], title)
    rows = [(n, esc(s[2]), s[3]) for n, s in enumerate(steps, 1)]
    return f'<h3>{title}</h3><div class="dia">{svg}</div><details open><summary>What each hop removes</summary>' + table(["#", "Hop", "Weak point removed"], rows) + "</details>"


T1 = tflow("Target flow 1 — Bracket order: one edge check per service, server-owned state, recheck at confirm",
           ["UI", "BFF (thin)", "Edge kit", "Core API", "Engine", "Event store"], [
    (0, 1, "propose (generated client)", "Removes the 12 header-less fetches: one client adds auth on every call"),
    (1, 2, "default-deny edge", "Removes 'passes when no key is set': anonymous mode becomes an explicit public-route list"),
    (2, 3, "POST /orders/bracket/propose", "Gates, sizing and fees computed once in Python; removes the TS copies and client-writable state"),
    (3, 5, "proposal row", "Removes the JSON file + in-memory Map; the proposal is an event with one writer"),
    (0, 3, "confirm (token)", "One confirm route; gates and price are rechecked at confirm"),
    (3, 4, "engine.submit", "Unchanged — already the single door"),
    (4, 5, "events (always on)", "Event store on by default in paper too; kill-switch state persisted as an event"),
    (3, 0, "typed receipt", "Bracket and plain order share one error mapping"),
])
T2 = tflow("Target flow 2 — Live tick: one feed service owns broker sockets",
           ["Broker WS", "Feed service", "Edge kit", "Core / BFF / UI"], [
    (3, 2, "subscribe", "One socket auth check, with a rate limit, shared by every consumer"),
    (2, 1, "subscribe", "One supervisor and one failover policy instead of two stacks"),
    (1, 0, "subscribe_quotes", "'No backend' and 'socket cap reached' become errors returned to the subscriber"),
    (0, 1, "tick", "Dropped-frame and handler-error counters feed one alert"),
    (1, 3, "frame", "Core strategies and the UI read the same stream"),
])
T3 = tflow("Target flow 3 — Chat: one agent runtime, typed tool arguments, parsed SQL",
           ["UI", "BFF (thin)", "Agent runtime", "Model gateway", "Tools"], [
    (0, 1, "message", "—"),
    (1, 2, "run turn", "One agent loop (the core one) instead of two"),
    (2, 3, "complete(tools)", "One place for provider, model, key and budget; no silent model swap — a rejected tool call is an error"),
    (3, 2, "tool call", "—"),
    (2, 4, "validated args", "Tool arguments validated against a typed schema before any constructor sees them"),
    (4, 4, "SQL via parser", "Query parsed and checked against the table allowlist; read-only connection"),
    (2, 1, "events", "Session persisted by the runtime that produced it; no cross-service write queue"),
])
T4 = tflow("Target flow 4 — Sync: every writer goes through one lake writer that holds the lock",
           ["CLI / route / script", "Lake writer", "Fetcher", "Broker", "Parquet lake"], [
    (0, 1, "request(window)", "CLI, route and scripts share one entry; root resolved in one place"),
    (1, 1, "acquire lake lock", "Lock taken inside the writer, so no caller can skip it"),
    (1, 2, "fetch", "Budget expiry and rate-gate timeout reported as failed symbols, not skipped ones"),
    (2, 3, "history", "—"),
    (1, 4, "atomic upsert", "In-place writes (clean, rename) become writer operations"),
    (1, 0, "typed report", "Job status persisted, not process memory"),
])

# ---------------------------------------------------------------- component map svg
def comp_map():
    b = lambda x, y, w, h, t, s="", cls="box": (f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="8" class="{cls}"/>'
                                                f'<text x="{x+w/2}" y="{y+22}" text-anchor="middle" class="bt">{esc(t)}</text>'
                                                + (f'<text x="{x+w/2}" y="{y+40}" text-anchor="middle" class="bs">{esc(s)}</text>' if s else ""))
    a = lambda x1, y1, x2, y2, n: (f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" class="msg" marker-end="url(#ah)"/>'
                                   f'<circle cx="{(x1+x2)/2}" cy="{(y1+y2)/2}" r="9" class="en"/><text x="{(x1+x2)/2}" y="{(y1+y2)/2+4}" text-anchor="middle" class="et">{n}</text>')
    o = ['<svg viewBox="0 0 940 470" role="img" aria-label="Component map" class="map">']
    o += [b(20, 20, 150, 52, "React UI", "157 files · browser"),
          b(20, 120, 150, 52, "BFF (Express)", "125 routes · :3090"),
          b(250, 120, 170, 52, "Core API (FastAPI)", "69 routes · :8080"),
          b(250, 20, 170, 52, "Gateway (FastAPI)", "20 routes · :8100"),
          b(500, 20, 150, 52, "Brokers (2 venues)", "REST + sockets", "box ext"),
          b(500, 120, 150, 52, "Paper broker", "in process", "box"),
          b(700, 20, 220, 52, "Model providers", "BFF: 5 call paths · core: 3", "box ext"),
          b(20, 230, 150, 52, "BFF files", ".data/*.json · uploads", "box store"),
          b(250, 230, 170, 52, "SQLite (13 tables)", "events · agent · workspace", "box store"),
          b(500, 230, 150, 52, "Parquet lake", "data/ohlcv", "box store"),
          b(700, 230, 220, 52, "Token + cooldown files", "runtime/<broker>/", "box store"),
          b(250, 340, 170, 52, "tradex CLI", "sync · serve · orders"),
          b(500, 340, 150, 52, "Scripts (25)", "manual · backfill, repair"),
          b(700, 340, 220, 52, "DuckDB query service", "read-only SQL · MCP"),
          b(20, 340, 150, 52, "Prometheus + alerts", "compose services", "box ext")]
    o += [a(95, 72, 95, 120, 1), a(170, 146, 250, 146, 2), a(150, 120, 270, 72, 3), a(420, 46, 500, 46, 4),
          a(420, 135, 500, 60, 5), a(420, 150, 500, 150, 6), a(170, 130, 700, 60, 7), a(400, 120, 720, 72, 8),
          a(95, 172, 95, 230, 9), a(335, 172, 335, 230, 10), a(420, 165, 520, 230, 11), a(400, 72, 540, 230, 12),
          a(335, 340, 335, 282, 13), a(420, 355, 560, 282, 14), a(575, 340, 575, 282, 15), a(700, 355, 640, 282, 16),
          a(600, 72, 780, 230, 17), a(95, 340, 280, 172, 18)]
    o.append("</svg>")
    return "".join(o)


MAP_EDGES = [
    (1, "UI → BFF (HTTP, SSE, WebSocket)", X + "frontend/lib/api.ts:27-58; " + X + "frontend/hooks/useLiveQuotes.ts:146-155"),
    (2, "BFF → Core API (26 fetch sites)", X + "backend/services/coreClient.ts:22-31"),
    (3, "BFF → Gateway (HTTP + WebSocket)", X + "backend/services/gateway.ts:291-375; " + X + "backend/services/wsTickRelay.ts:32-35"),
    (4, "Gateway → brokers (data only)", G + "brokers.py:231-246; " + R + "data_only.py:128"),
    (5, "Core API → brokers (live mode)", R + "startup.py:599-605"),
    (6, "Core API → paper broker", R + "session_impl.py:624; " + R + "paper_book_fill_source.py:174"),
    (7, "BFF → model providers", X + "backend/services/openrouter.ts:340; " + X + "backend/services/geminiAgent.ts:205-218"),
    (8, "Core API → model providers", I + "agent/llm.py:70-101; " + I + "agent/llm_openai.py:99-129"),
    (9, "BFF → its files", X + "backend/services/orderProposals.ts:59-71; " + X + "backend/services/intradayEdge.ts:1489-1505"),
    (10, "Core API → SQLite", E + "sqlite_event_store.py:938; " + I + "agent/store.py:154; " + I + "workspace_store.py:47"),
    (11, "Core API → lake (read; gap-sync writes)", I + "routes/chart.py:297; " + I + "routes/lake_query.py:2039"),
    (12, "Gateway → lake (read) and fundamentals parquet (write)", G + "history.py:277-289; " + G + "fundamentals.py:274"),
    (13, "CLI → SQLite / engine", I + "cli.py:253; " + I + "cli.py:336"),
    (14, "CLI sync → lake (write, with lock)", I + "cli.py:513-530; " + MD + "sync_service.py:463"),
    (15, "Scripts → lake (write, no lock)", "trading/scripts/backfill_parquet.py:322; trading/scripts/clean_datalake.py:44"),
    (16, "DuckDB service → lake (read)", "services/duckdb-analytics/src/duck_analytics/catalog.py:68-84"),
    (17, "Brokers → token files (every process that builds a broker)", B + "common/token_lifecycle.py:670-697"),
    (18, "Prometheus → Core API /metrics", "deploy/prometheus.yml; " + I + "fastapi_app.py:537-558"),
]

# ---------------------------------------------------------------- layer diagram
LAYERS = [["interfaces", "gateway"], ["runtime", "application"], ["replay", "strategy", "services/duckdb-analytics"],
          ["execution", "market_data", "brokers", "analytics"], ["config", "reactive", "observability"], ["domain", "httputil"]]


def layer_svg():
    pos, o = {}, ['<svg viewBox="0 0 940 440" role="img" aria-label="Python package layers and measured imports" class="map">']
    for r, row in enumerate(LAYERS):
        y = 16 + r * 72
        gap = 940 / (len(row) + 1)
        for i, p in enumerate(row):
            pos[p] = (gap * (i + 1), y + 20)
    for e in EDGES:
        (x1, y1), (x2, y2) = pos[e["from"]], pos[e["to"]]
        o.append(f'<line x1="{x1}" y1="{y1+20}" x2="{x2}" y2="{y2-20}" class="dep" stroke-width="{min(3.5, 0.6 + e["count"] / 30):.1f}"/>')
    for p, (x, y) in pos.items():
        name = p.replace("services/", "")
        o.append(f'<rect x="{x-78}" y="{y-20}" width="156" height="40" rx="7" class="box"/><text x="{x}" y="{y-2}" text-anchor="middle" class="bt">{esc(name)}</text>'
                 f'<text x="{x}" y="{y+13}" text-anchor="middle" class="bs">{M["files"]["app_by_component"].get(p, 0)} files · {M["loc"]["app_by_component"].get(p, 0):,} lines</text>')
    o.append("</svg>")
    return "".join(o)


EDGE_ROWS = [(esc(e["from"]), esc(e["to"]), e["count"], e["lazy"], c(e["example"])) for e in EDGES]

# ---------------------------------------------------------------- module table
GROW = {"domain": ("2026-08-07", 117, 3), "brokers": ("2026-08-07", 137, 2), "analytics": ("2026-09-26", 39, 3), "application": ("2026-09-26", 11, 1),
        "config": ("2026-09-26", 26, 3), "execution": ("2026-09-26", 87, 2), "interfaces": ("2026-09-26", 139, 2), "market_data": ("2026-09-26", 82, 1),
        "observability": ("2026-09-26", 23, 2), "reactive": ("2026-09-26", 21, 1), "replay": ("2026-09-26", 38, 3), "runtime": ("2026-09-26", 120, 2),
        "strategy": ("2026-09-26", 59, 2), "gateway": ("2026-11-06", 144, 1), "httputil": ("2026-11-19", 1, 1), "services/duckdb-analytics": ("2026-08-30", 23, 1),
        "vibe-trading/backend": ("2026-12-07", 63, 1), "vibe-trading/frontend": ("2026-12-07", 63, 1), "trading": ("2026-08-07", 566, 5), "tests": ("2026-08-07", 79, 3)}
bp, bt = M["broad_py"]["app_by_component"], M["broad_ts"]["app_by_component"]
MOD_ROWS = []
for k in ["domain", "httputil", "config", "reactive", "observability", "brokers", "market_data", "analytics", "execution", "strategy", "replay",
          "application", "runtime", "interfaces", "gateway", "services/duckdb-analytics", "vibe-trading/backend", "vibe-trading/frontend", "trading", "tests"]:
    h = bp.get(k) or bt.get(k) or {}
    tot = sum(h.values())
    sw = tot - h.get("re-raise", 0) - h.get("return error value", 0)
    g = GROW[k]
    MOD_ROWS.append((esc(k), M["files"]["app_by_component"].get(k, 0), f'{M["loc"]["app_by_component"].get(k, 0):,}', f'{M["test_functions"]["by_component"].get(k, 0):,}',
                     tot or "–", (f"{sw} ({100*sw//tot}%)" if tot else "–"), g[0], g[1], g[2]))

py, ts = M["broad_py"]["app_by_class"], M["broad_ts"]["app_by_class"]
CL = ["re-raise", "return error value", "return default", "log and continue", "handle without log (silent)", "silent"]
ERR_ROWS = [(k if k != "handle without log (silent)" else "silent (other statements, no log)", py.get(k, 0), ts.get(k, 0), py.get(k, 0) + ts.get(k, 0)) for k in CL]
pyt, tst = sum(py.values()), sum(ts.values())
pys, tss = pyt - py["re-raise"] - py["return error value"], tst - ts["re-raise"] - ts["return error value"]
ERR_ROWS.append(("<b>Total</b>", f"<b>{pyt}</b>", f"<b>{tst}</b>", f"<b>{pyt+tst}</b>"))
ERR_ROWS.append(("<b>Swallowed</b> (all but the first two rows)", f"<b>{pys} ({100*pys/pyt:.0f}%)</b>", f"<b>{tss} ({100*tss/tst:.0f}%)</b>", f"<b>{pys+tss} ({100*(pys+tss)/(pyt+tst):.0f}%)</b>"))

CSS = """
:root{--bg:#fbfaf7;--fg:#1d1d1b;--mut:#62605a;--line:#d9d6cd;--card:#fff;--acc:#1f5f8b;--warn:#b4530a;--ok:#2f6f3e;--bad:#a12c2c;--code:#f1efe8}
@media(prefers-color-scheme:dark){:root{--bg:#161614;--fg:#e9e7e1;--mut:#a3a098;--line:#3a3934;--card:#1f1f1c;--acc:#7db7de;--warn:#e89a4c;--ok:#7fc08d;--bad:#e58080;--code:#2a2925}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.55 system-ui,-apple-system,Segoe UI,sans-serif}
main{max-width:1060px;margin:0 auto;padding:28px 20px 80px}h1{font-size:28px;line-height:1.2;margin:0 0 6px}h2{font-size:21px;margin:44px 0 10px;padding-top:14px;border-top:1px solid var(--line)}
h3{font-size:16px;margin:26px 0 8px}p{margin:8px 0}.sub{color:var(--mut)}code{font:12.5px ui-monospace,Menlo,monospace;background:var(--code);padding:1px 4px;border-radius:3px;word-break:break-word}
.tw{overflow-x:auto}table{border-collapse:collapse;width:100%;margin:8px 0;font-size:13.5px}th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line);vertical-align:top}th{color:var(--mut);font-weight:600}
.tag{font-size:11px;padding:1px 6px;border-radius:9px;border:1px solid var(--line);color:var(--mut);white-space:nowrap}.tag.measured{color:var(--ok);border-color:var(--ok)}.tag.inferred{color:var(--warn);border-color:var(--warn)}
.pass{color:var(--ok);font-weight:700}.partial{color:var(--warn);font-weight:700}.fail{color:var(--bad);font-weight:700}
.verdict{background:var(--card);border:1px solid var(--line);border-left:5px solid var(--acc);border-radius:8px;padding:16px 18px;margin:16px 0;font-size:17px}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:10px;margin:14px 0}.kpi{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:12px 14px;text-decoration:none;color:inherit;display:block}
.kpi b{display:block;font-size:26px;line-height:1.1}.kpi span{color:var(--mut);font-size:13px}.kpi:hover{border-color:var(--acc)}
.dia{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:8px;overflow-x:auto}svg{display:block;width:100%;min-width:760px;height:auto}
.actor,.box{fill:var(--bg);stroke:var(--fg);stroke-width:1}.box.store{stroke-dasharray:0;fill:var(--code)}.box.ext{stroke-dasharray:5 3}.at,.bt{font:600 12px system-ui;fill:var(--fg)}.bs{font:10.5px system-ui;fill:var(--mut)}
.life{stroke:var(--line);stroke-dasharray:3 3}.msg{stroke:var(--fg);stroke-width:1.2}.msg.weak{stroke:var(--warn);stroke-width:1.8}.mt{font:11px system-ui;fill:var(--fg)}.mt.wk{fill:var(--warn);font-weight:600}
.dep{stroke:var(--acc);opacity:.45}.en{fill:var(--card);stroke:var(--acc)}.et{font:600 10px system-ui;fill:var(--acc)}.wk{color:var(--warn)}.cap{color:var(--mut);font-size:13px}
details{margin:8px 0}summary{cursor:pointer;color:var(--acc);font-size:14px}nav.tabs{position:sticky;top:0;background:var(--bg);padding:10px 0;z-index:2;display:flex;gap:8px;border-bottom:1px solid var(--line)}
nav.tabs button{font:inherit;padding:6px 16px;border-radius:18px;border:1px solid var(--line);background:var(--card);color:var(--fg);cursor:pointer}nav.tabs button[aria-pressed=true]{background:var(--acc);color:var(--bg);border-color:var(--acc)}
body[data-view=existing] .proposed,body[data-view=proposed] .existing{display:none}ul{margin:6px 0;padding-left:20px}li{margin:3px 0}
.layers{display:grid;gap:6px;margin:10px 0}.layer{display:grid;grid-template-columns:150px 1fr;gap:10px;background:var(--card);border:1px solid var(--line);border-radius:8px;padding:10px 12px}.layer b{color:var(--acc)}
.side{border:1px dashed var(--acc);border-radius:8px;padding:10px 12px;margin:10px 0}
@media print{nav.tabs{display:none}body[data-view] .proposed,body[data-view] .existing{display:block}}
"""

DEFS = '<svg width="0" height="0" style="position:absolute"><defs><marker id="ah" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto"><path d="M0 0L8 4L0 8z" fill="currentColor"/></marker><marker id="ahw" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto"><path d="M0 0L8 4L0 8z" fill="#b4530a"/></marker></defs></svg>'

P = []
w = P.append
w(f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Architecture review — prototype set or platform?</title><style>{CSS}</style></head><body data-view="existing">{DEFS}<main>
<h1>A platform core with two prototype-stage services joined to it</h1>
<p class="sub">Architecture review of one repository · commit <code>6f889923</code> (2026-12-10, branch <code>main</code>) · read from a clean export of that commit · report written 2026-12-11 · not fetched: the copy may be stale against the remote.</p>
<nav class="tabs"><button id="bE" aria-pressed="true" onclick="v('existing')">Existing</button><button id="bP" aria-pressed="false" onclick="v('proposed')">Proposed</button></nav>

<div class="existing">
<h2 id="verdict">1 · Verdict: the Python core meets the platform signals; the gateway and the UI service repeat its jobs instead of sharing them</h2>
<div class="verdict">The repository is a platform core (16 Python packages with machine-enforced layers and single-writer tables) to which a market-data gateway and a Node/React application were joined as separate services that each re-implement auth, rate limiting, live feed, history, agent loop and trading math — so it is part-way between a set of prototypes and a platform: 2 of 8 platform signals pass, 5 are partial and 1 fails.</div>
<div class="kpis">
<a class="kpi" href="#layers"><b>0 / 16</b><span>import-contract violations across 16 enforced layer contracts, 49 measured package edges</span></a>
<a class="kpi" href="#stores"><b>13 / 13</b><span>SQLite tables with exactly one writing file — against 10+ write paths into the parquet lake, 2 of which take the lock</span></a>
<a class="kpi" href="#xcut"><b>3 → 8</b><span>three services, three auth designs, about eight credential-check sites; 12–25 of 89 core routes carry no auth dependency</span></a>
<a class="kpi" href="#twice"><b>6</b><span>rate-limiter families; also 3 history routes, 2 live-feed stacks, 2 agent loops, 8 model call paths</span></a>
<a class="kpi" href="#contracts"><b>43</b><span>exported TypeScript type names declared in both UI and BFF; 9 live in the shared folder</span></a>
<a class="kpi" href="#errors"><b>82%</b><span>of 497 broad handlers in application code swallow the error (74% Python, 95% TypeScript)</span></a>
<a class="kpi" href="#release"><b>0 / 547</b><span>0 hand-ported commits in the last 100; local main is 547 commits ahead of the remote ref, and CI has no deploy job</span></a>
<a class="kpi" href="#change"><b>66%</b><span>of 294 feature commits touch one top-level module (median 3 files, mean 1.6 modules)</span></a>
</div>
""")
w(table(["Platform signal", "Result", "Evidence"], [
    ("Cross-cutting concerns are enforced in one place every request passes through", '<span class="partial">Partial</span>', f"Gateway and BFF each use one middleware ({c(G+'app.py:148-182')}, {c(X+'backend/app.ts:74')}); the core API attaches auth per route and has no app-level check ({c(I+'fastapi_app.py:313-314')}). No shared implementation across the three. <a href='#xcut'>§5</a>"),
    ("Each job has one implementation", '<span class="fail">Fail</span>', "Six rate-limiter families, three history routes, two feed stacks, two agent loops, fee and indicator math in both Python and TypeScript. <a href='#twice'>§5</a>"),
    ("Contracts are defined once and shared", '<span class="partial">Partial</span>', f"Python wire models are mostly central ({c(I+'contracts.py')}), guarded by a test; 43 type names are redeclared across UI and BFF and the BFF→core contract is 26 hand-written fetch sites. <a href='#contracts'>§2</a>"),
    ("Layers are enforced by tests or lint, not by convention", '<span class="pass">Pass</span>', f"16 import-linter contracts run in CI ({c('.github/workflows/quality-gate.yml')} step “Import-linter”), 0 violations, 0 ignore entries. Scope: Python only; the TypeScript app has type-check only. <a href='#layers'>§3</a>"),
    ("A typical change stays inside one module", '<span class="partial">Partial</span>', "66% of feature commits touch one top-level module; a new quote field touched 4 modules, a new gateway endpoint 1. <a href='#change'>§4</a>"),
    ("Each store has one writer", '<span class="partial">Partial</span>', "All 13 SQLite tables: one writer. Parquet lake: 10+ write paths, two in place. UI local storage overwrites server intraday state on load. <a href='#stores'>§2</a>"),
    ("CI blocks a broken change before deploy", '<span class="partial">Partial</span>', "CI runs lint/type ratchets, import contracts, tests with an 85% coverage floor, and a Docker build; there is no deploy job, deploy is a manual compose command, and the local release branch is 547 commits ahead of the remote ref. <a href='#release'>§4</a>"),
    ("Releases flow forward without hand-porting", '<span class="pass">Pass</span>', "0 patch-equivalent commits between main and any other branch (two methods); all 30 other branches are 0 commits ahead of main. <a href='#release'>§4</a>"),
]))
w(f"""<p class="cap">Left out of the verdict because it could not be verified from this copy: whether the remote is as far behind as the local ref says, whether branch protection exists, the coverage figure quoted in CI comments, and any runtime behaviour (nothing was run).</p>

<h3 id="orient">Orientation {MEAS}</h3>""")
w(table(["Item", "Value", "Command"], [
    ("Commit judged", "<code>6f889923</code>, 2026-12-10, branch main; working tree had 150 uncommitted paths, which were excluded by reading <code>git archive HEAD</code>", c("git rev-parse HEAD; git status --porcelain | wc -l")),
    ("Languages", "Python 1,086 files · TypeScript 204 · TSX 178", c("scripts/measure.py → files.source_by_ext")),
    ("Frameworks", "FastAPI + uvicorn (two services), Express + Vite + React 19 (one service), DuckDB, SQLite, pyarrow; uv workspace, npm lockfile", c("pyproject.toml; vibe-trading/package.json")),
    ("Entry points", f"{c('tradex serve')} (core API, {c('deploy/Dockerfile:164')}); {c('tradex-gateway serve')} ({c('deploy/compose.yml:179-180')}); {c('tsx server.ts')} (BFF + UI, {c('vibe-trading/package.json')}); {c('tradex sync')} and other CLI commands ({c(I+'cli.py:279')}); DuckDB MCP server ({c('services/duckdb-analytics/src/duck_analytics/mcp/server.py')}); 25 manual scripts", "see component map"),
    ("Deploy target", "One Docker Compose stack on one machine: api, vibe (profile), gateway (profile), alert webhook receiver; no cluster manifests", c("deploy/compose.yml:42-297")),
    ("Size", f"{M['files']['source']:,} source files = {M['files']['app']} application + {M['files']['test']} test + {M['files']['other_source']} scripts/tooling/root; 215 routes; 1,358 commits (2026-08-07 → 2026-12-10); 8,095 test functions", c("scripts/measure.py; scripts/ts_routes.py; git rev-list --count main")),
]))
w(f"""<p class="cap">Route count, two ways: Python — 89 by AST (85 decorators + 4 <code>add_api_route</code>) and 85 + 4 by grep, agreeing. Express — the first single-line regex found 73; a multi-line pass found 125, because 52 registrations put the path on the next line. 125 is reported and matches an independent hand count per file. Plus 1 WebSocket relay. Total 89 + 125 + 1 = 215.</p>

<h2 id="map">2 · Component map: three services, four kinds of store, and no queue between them</h2>
<div class="dia">{comp_map()}</div>
<p class="cap">Solid boxes are processes, shaded boxes are stores, dashed boxes are external. Numbered edges are proved below. There is no message queue or cache service; services talk over HTTP and sockets, and share the lake and token files on disk.</p>
<details><summary>Proof for each numbered edge</summary>{table(["#", "Edge", "Proof (file:line)"], [(n, esc(t), c(p)) for n, t, p in MAP_EDGES])}</details>
""")
w(table(["Component", "Owns", "Starts as", "Calls"], [
    ("Core API (<code>interfaces</code> + <code>runtime</code>)", "Orders, positions, backtests, charts, lake queries, agent sessions, workspace blobs", c("tradex serve"), "execution, strategy, replay, market_data, brokers, analytics, DuckDB service, model providers"),
    ("Gateway", "Quotes, history, chains, depth, fundamentals, news, live stream for two brokers with failover", c("tradex-gateway serve"), "brokers (data only), market_data (lake read), runtime (session boot)"),
    ("BFF + UI (<code>vibe-trading</code>)", "Chat agent, intraday screener and sizer, dashboards, backtest lab, options math, order proposals", c("tsx server.ts"), "Core API, Gateway, model providers, news providers"),
    ("Domain + engines (13 packages)", "Types, execution engine, risk, fees, strategies, indicators, replay, parquet storage, sync", "imported; no process of their own", "each other, downward only"),
    ("CLI and scripts", "Sync, backfill, repair, audits", "manual", "brokers, lake, engine"),
    ("Observability", "Metrics registry, Prometheus rules, alert webhook", c("deploy/compose.yml:267-297"), "scrapes core <code>/metrics</code>"),
]))
w(f"""
<h3 id="features">Feature map: Python features share the engine packages; features in the Node service keep their own copy of the logic {INF}</h3>""")
w(table(["Feature", "UI", "API", "Logic", "Data", "Model", "Shared or own copy"], [
    ("Order entry", "Intraday page", "BFF propose/confirm → core <code>/orders</code>", "Gates + sizing in TS; risk + engine in Python", "JSON file + SQLite events", "–", "Engine shared; gating and fees duplicated in TS (two TS fee models: " + c(X+"backend/services/intradayFees.ts:50") + ", " + c(X+"backend/services/intradayAnalytics.ts:376-431") + ")"),
    ("Live quotes", "Dashboard, desk", "BFF relay → gateway stream", "Gateway hub; core has its own feed", "memory", "–", "Two feed stacks"),
    ("Backtest", "Lab, chat", "BFF → core <code>/api/lake/simulate</code>; core <code>/api/charts/backtest</code>", "Python engine; chat path adds TS metrics (" + c(X+"backend/services/backtestData.ts:322-347") + ")", "lake; run list in BFF memory", "tool", "Engine shared; metrics recomputed in TS"),
    ("Chat agent", "Agent page", "BFF sessions", "BFF loop, 19 tools", "core entity store", "5 call paths", "Own copy; core has a second loop with 4 tools"),
    ("Market overview", "Dashboard", "BFF", "TS aggregation", "gateway, core", "–", "Own"),
    ("Options", "Options page", "BFF", "Black–Scholes in TS (" + c(X+"backend/services/optionsMath.ts:27") + ")", "gateway chains", "–", "Own"),
    ("Datalake sync", "chat tool", "core route, CLI, scripts", "SyncService", "parquet", "–", "Shared service, several entries"),
    ("Charts + indicators", "(chart UI removed)", "core <code>/api/charts/*</code>", "analytics package", "lake", "–", "Shared; UI also has " + c(X+"frontend/lib/indicators.ts:3-91")),
]))
w(f"""
<h3 id="contracts">Contracts: defined once inside Python, copied across the TypeScript boundary {MEAS}</h3>
<ul>
<li>Python request/response models are mostly in one file ({c(I+'contracts.py:61-552')}); a guard test forbids untyped route bodies ({c('tests/test_guardrails.py:452')}). 16 more models sit in route files, and backtest, agent and lake routes return plain dicts with no response model ({c(I+'routes/chart.py:1088-1102')}). {INF}</li>
<li>TypeScript: 361 exported type names; 44 are declared in more than one file, 43 of them once in the BFF and once in the UI; 9 live in <code>shared/</code>. Example: <code>StockCandidate</code> at {c(X+'backend/services/intradayEdge.ts:195')} and {c(X+'frontend/lib/intradayEdge.ts:178')}. Command: <code>scripts/ts_types.py</code>.</li>
<li>The BFF→core contract is 26 hand-written <code>fetch</code> call sites in one file ({c(X+'backend/services/coreClient.ts')}; <code>grep -c "fetch("</code>), each with its own timeout and catch.</li>
<li>Table and column names reach a prompt: the SQL tool description sent to the model names the <code>ohlcv</code> view and its columns ({c(X+'backend/services/toolRegistry.ts:842-847')}). Core field names such as <code>trade_log</code> reach UI components unchanged ({c(X+'frontend/components/run/RunDetail.tsx:273')}). {INF}</li>
<li>Same class name, two definitions: <code>HistoryRequest</code> ({c(I+'contracts.py:401')}, {c(G+'models.py:10')}) and <code>FeedSupervisor</code> ({c(R+'feed_supervisor.py:40')}, {c(G+'feed_supervisor.py:30')}).</li>
</ul>

<h3 id="stores">Data ownership: every SQLite table has one writer; the parquet lake has more than ten {MEAS}</h3>""")
w(table(["Store", "Writers", "Finding"], [
    ("13 SQLite tables (events, idempotency, risk_baselines, validation report, workspace, 7 agent tables)", "1 file each", f"One writer per table. Four execution tables share one database file through four separate connections opened at {c(R+'startup.py:326-357')}. Command: <code>scripts/stores.py</code>"),
    ("Parquet lake <code>data/ohlcv</code>", "10+ paths", f"Storage module ({c(MD+'parquet_storage.py:442')}), CLI sync, core gap-sync route, universe sync, 6 scripts; two scripts write files in place ({c('trading/scripts/clean_datalake.py:44')}, {c('trading/scripts/rename_symbol.py:70')}). The lake lock is taken at 3 call sites only ({c('grep -rn \"sync_lock(\"')}). Root is resolved five different ways, four of them relative to the working directory. {INF} for the resolver count."),
    ("Fundamentals parquet", "2 processes", f"Gateway ({c(G+'fundamentals.py:274')}) and a sync script; read-modify-write under an in-process lock only. {INF}"),
    ("Broker token files", "every process that builds a broker", f"Core API, gateway, CLI and 15 script call sites; serialized by a file lock ({c(B+'common/token_lifecycle.py:536-540')}). {INF}"),
    ("BFF JSON files", "1 file each", f"Order proposals and intraday state; on page load the UI pushes its local-storage copy over the server state ({c(X+'frontend/pages/IntradayEdge.tsx:86-92')}). {INF}"),
    ("Process memory only", "–", f"HTTP sessions, rate-limit windows, kill switch ({c(E+'kill_switch.py:90')}), replay guard, gap-sync job status, BFF backtest runs ({c(X+'backend/services/backtestData.ts:24')}), BFF persistence queue. {INF}"),
    ("Copied between stores", "–", f"Chat sessions and settings — including provider API keys — are held in BFF memory and copied to the core entity store ({c(X+'backend/services/settingsPersistence.ts:105-112')}). {INF}"),
]))
w(f"""
<h3 id="config">Configuration: about 119 settings; the gateway reads its 36 in one file, the BFF reads 26 where they are used {MEAS}</h3>
<ul><li>83 names by direct environment reads (AST for Python, regex for TypeScript) plus 36 gateway names read from a mapping in one config file = about 119. The first scan missed the gateway because it reads <code>source.get(...)</code>; the second scan (<code>scripts/env2.py</code>) explains the gap.</li>
<li>9 names are read in more than one file. 2 have defaults that disagree: the default broker (<code>PAPER</code> at {c('config/src/tradex_config/env.py:96')} vs <code>'dhan'</code> at {c('trading/scripts/sync_universe.py:71')}) and the model base address (literal vs constant, same value).</li>
<li>Reads by component: config 20, runtime 21, interfaces 11, BFF 26, scripts 6. A pre-commit hook restricts direct reads in Python to named files ({c('.pre-commit-config.yaml')}); nothing equivalent covers the BFF.</li>
<li>Feature switches on the traced flows: live-orders flag, kill-switch seed, lake bridge fallback ({c(X+'backend/services/duckdbService.ts:13')}), prompt switch, anonymous gateway mode, experimental tabs.</li></ul>

<h2 id="layers">3 · Dependencies and layers: 16 contracts, 49 edges, no violation and no cycle</h2>
<div class="dia">{layer_svg()}</div>
<p class="cap">{MEAS} Each line is a measured import edge between packages (thicker = more import statements); every line points down. Built from <code>ast</code> import nodes in {M['files']['app']} application files by <code>scripts/measure.py</code>; checked against <code>[tool.importlinter]</code> in <code>pyproject.toml</code> by <code>scripts/stores.py</code>: 16 “forbidden” contracts, 0 measured edges violate one, 0 <code>ignore_imports</code> entries, 0 mutual package pairs.</p>
<details><summary>All 49 edges with a proving import</summary>{table(["From", "To", "Imports", "Inside functions", "Example (file:line)"], EDGE_ROWS)}</details>
<ul>
<li><b>Intended vs real.</b> The intended order (folder names, contracts) is domain ← brokers ← engines ← runtime ← interfaces. Real imports match it. One package, <code>interfaces</code>, has no contract of its own; it is the top layer, so nothing is forbidden to it. {MEAS}</li>
<li><b>Deferred imports.</b> 161 of 334 cross-package imports made by <code>interfaces</code> and <code>runtime</code> sit inside functions (e.g. 28 of 30 from interfaces to market_data). They respect the layer rules but hide the dependency from module-level readers. {MEAS}</li>
<li><b>No layer rule for TypeScript.</b> BFF and UI both import <code>shared/</code> (11 and 15 imports) and not each other; that is convention, checked only by the compiler. {MEAS}</li>
<li><b>Pinning.</b> Python: one lockfile with 99 packages; manifests use 93 upper-bounded ranges and 4 open lower bounds; CI installs with <code>--frozen</code>. Node: one lockfile; 53 caret ranges in the manifest; CI uses <code>npm ci</code>. Python 3.12 in CI and image. {MEAS}</li>
<li><b>Versions and binaries.</b> No <code>v1/v2</code> module pairs in application code (7 test files are named <code>*_v3_port</code>). No wheels or native binaries in git; 14 font files and 4 images are. 0 identical source files. {MEAS}</li>
</ul>

<h2 id="flows">4 · Flows: every core flow crosses a step that depends on a flag, a prompt or a swallowed error</h2>
{F1}{F2}{F3}{F4}

<h3 id="release">Release flow: changes flow forward with no hand-porting, but nothing in CI deploys and the release branch is not on the remote {MEAS}</h3>""")
w(table(["Step", "What the repo shows", "Command / file"], [
    ("Branch", "30 other branches, all 0 commits ahead of main (113–910 behind); 27 worktrees; 78 merge commits in history, 0 among the last 100 commits", c("scripts/githist.sh; git log -100 --format=%P main | awk 'NF>1' | wc -l")),
    ("PR", "Not verifiable from the repository: no merge subjects reference a pull request; merges are local “merge: track …” commits", c("git log --merges --format=%s main")),
    ("CI checks", "lint ratchet (baseline 111), type ratchet (baseline 0), import contracts, complexity gate, tests with coverage ≥ 85% and per-package floors, Node type-check + two test suites, clean install, Docker build and smoke; a second workflow runs parity tests on every branch", c(".github/workflows/quality-gate.yml; .github/workflows/parity.yml")),
    ("Blocks a deploy?", "No deploy job exists. A manual script repeats the gate before a deploy", c("scripts/predeploy_gate.sh")),
    ("Deploy", "Manual: <code>docker compose up</code> on one machine; the vibe image runs the dev server (<code>npm run dev</code>)", c("deploy/compose.yml; deploy/Dockerfile.vibe:29")),
    ("Environments", "One. Paper vs live is a runtime mode, not an environment", c("deploy/compose.yml:73-74")),
    ("Hand-ported changes in last 100 commits", "0 (patch-id match against commits not reachable from main); second way, <code>git cherry</code> against every branch: 0", c("scripts/githist.sh")),
    ("Drift", "Local main is 547 commits ahead of the remote-tracking ref, whose tip is dated 2026-11-06. The quality gate triggers on push and pull request, so by local refs those 547 commits have not run it on the remote. Not fetched; may be stale", c("git rev-list --left-right --count origin/main...main")),
]))
w(f"""
<h3 id="change">Change flow: a new endpoint stays in one module; a new field or metric crosses four {MEAS}</h3>""")
w(table(["Change", "Kind", "Files", "Test files", "Modules (non-test)"], [
    ("<code>3b1a0d3e</code> fundamentals routes", "new endpoint", 3, 1, "1 — gateway"),
    ("<code>638b24e1</code> lot size on endpoints", "new field", 8, 4, "1 — gateway"),
    ("<code>4de0a2ac</code> broker prev-close on quotes", "new field", 14, 5, "4 — brokers, domain, gateway, docs"),
    ("<code>818e2ab9</code> slippage, trailing stops, richer metrics", "new metric", 12, 4, "4 — analytics, strategy, replay, execution"),
    ("<code>d4d1ed78</code> market-history agent tool", "new tool", 5, 2, "1 — interfaces"),
    ("<code>04bafc01</code> pane frames from tool results", "tool change", 6, 2, "1 — interfaces"),
    ("<code>05ac6b92</code> entity store + routes", "new store", 4, 2, "1 — interfaces"),
    ("<code>866f895d</code> intraday screener moved to core route", "port", 4, 1, "2 — BFF, interfaces"),
    ("<code>cdfc2e17</code> core simulate route", "new endpoint", 3, 1, "1 — interfaces"),
    ("<code>ed5c7b53</code> broker retry configuration", "config", 1, 0, "1 — brokers"),
]))
w(f"""<p class="cap">Across all 294 non-merge <code>feat</code> commits: median 3 files, mean 6.9 files, mean 1.62 top-level modules, 66% touch exactly one. Command: <code>git log --no-merges --name-only -E --grep='^feat'</code> piped to awk (in the session log). No tenant or client onboarding change exists in history: the system is single-operator.</p>

<h3 id="growth">Growth timeline: one tree until late September, split into packages in one day, two services added after {MEAS}</h3>
<ul>
<li>2026-08-07 first commit: <code>domain</code>, <code>brokers</code>, <code>trading</code>, <code>tests</code>. 2026-08-12 first CI workflow (commit <code>84f70c2c</code>, 23 commits in).</li>
<li>2026-09-26: 11 packages first appear on the same day (analytics, application, config, execution, interfaces, market_data, observability, reactive, replay, runtime, strategy) — an extraction from <code>trading</code>.</li>
<li>2026-11-06 <code>gateway</code>; 2026-11-19 <code>httputil</code>; 2026-12-07 <code>vibe-trading</code> (63 commits in 4 days).</li>
<li>Retired: 14 top-level directories existed in history and are gone at HEAD, including <code>frontend</code> (2026-08-24 → 09-29), <code>apps</code>, <code>poc</code>, <code>research</code>, <code>shared</code>, <code>persistence</code>, <code>operations</code>; tests assert they stay gone ({c('tests/test_removed_surfaces.py:14')}).</li>
<li>Authorship: 5 commit identities; one accounts for 95.9% of commits. Per module 1–3 identities; <code>trading</code> has 5. Commits per month: 316, 350, 120, 294, 278.</li>
</ul>

<h2 id="quality">5 · Design quality findings</h2>
<h3 id="xcut">Cross-cutting concerns: one place per service in two services, per route in the third, and shared by none</h3>""")
w(table(["Concern", "Core API", "Gateway", "BFF", "One place?"], [
    ("Identity / auth", f"Per route and per router; no app-level check. 12 routes are in files that never reference the auth dependency {MEAS}; reading the route files adds 13 more GET routes {INF} ({c(I+'routes/market_data.py:27')}, {c(I+'routes/portfolio.py:21')}, {c(I+'routes/orders.py:164')}). Passes everything when no key is set ({c(I+'auth/deps.py:128-129')})", f"One HTTP middleware ({c(G+'app.py:148-157')}); socket checked separately", f"One middleware ({c(X+'backend/app.ts:74')}); socket checked separately; loopback passes without a token", '<span class="partial">Per service</span>'),
    ("Tenant isolation", "None — single operator, one account", "None", "None", "n/a"),
    ("Authorization", "Mode gates (paper/live, live-orders flag) inside handlers", "Orders disabled at session build", "Confirm token", '<span class="fail">Per feature</span>'),
    ("Audit", f"Log line on 4 order mutations ({c(I+'routes/orders.py:359-375')}); durable order events in SQLite", "–", "–", '<span class="fail">Per route</span>'),
    ("Request / correlation id", f"No HTTP middleware; idempotency key bound inside the engine ({c(E+'engine.py:634')})", "–", "–", '<span class="fail">No</span>'),
    ("Metrics", f"One registry, one endpoint ({c(I+'fastapi_app.py:537-558')}); increments at call sites", "Own metrics class", "–", '<span class="partial">Per service</span>'),
    ("Rate limits", f"Orders and login only ({c(I+'fastapi_app.py:401-404')})", f"All HTTP routes ({c(G+'auth.py:34-104')})", "None found", '<span class="fail">No</span>'),
    ("Model access", "Provider chosen by env; client may pass the model id", "–", "5 call paths; keys settable from the UI", '<span class="fail">No</span>'),
    ("Tracing", "None found", "None found", "None found", '<span class="fail">No</span>'),
]))
w(f"""<p class="cap">Credential checks are written about eight times: one comparison primitive ({c('httputil/src/tradex_http/keys.py:8-16')}) called from five places in the core and three in the gateway, plus a separate implementation in the BFF ({c(X+'backend/services/config.ts:108-130')}). {INF}</p>

<h3 id="twice">Jobs done more than once {INF}</h3>""")
w(table(["Job", "Implementations", "Where"], [
    ("Rate limiting", 6, f"{c('domain/src/tradex_domain/rate_limiting.py:55')}, {c(G+'auth.py:34')}, {c(G+'budget.py:41')}, {c(I+'auth/rate_limit.py:46')}, {c('strategy/src/tradex_strategy/core/scanner_limits.py:35')}, mint cooldown guard"),
    ("History route", 3, f"{c(G+'routes/history.py:16')}, {c(I+'routes/market_data.py:115')}, {c(I+'routes/chart.py:442')}"),
    ("Live feed supervision", 2, f"{c(G+'live.py:331')} and {c(R+'market_feed.py:351')}"),
    ("Agent loop", 2, f"{c(I+'agent/loop.py:141')} (4 tools) and {c(X+'backend/services/geminiAgent.ts:493')} (19 tools)"),
    ("Model call path", "3 + 5", "core: three provider modules behind one interface; BFF: five separate paths"),
    ("Strategy registry", 2, f"{c(I+'routes/chart.py:151')} and {c(I+'agent/tools.py:207')}"),
    ("Intraday fee model", 3, f"{c(E+'fees.py')}, {c(X+'backend/services/intradayFees.ts:50')}, {c(X+'backend/services/intradayAnalytics.ts:376')}"),
    ("ATR / VWAP / beta", "Python + 2 in TS", f"analytics package; {c(X+'backend/services/intradayIndicators.ts:35-165')}; {c(X+'backend/services/intradayAnalytics.ts:83-311')}"),
    ("Env-file parsing", 2, f"{c('config/src/tradex_config/env.py:208')} and {c(I+'routes/lake_query.py:126')}"),
    ("Lake read path", 3, "storage module, DuckDB (6 connect sites in one route file), direct pandas/pyarrow"),
    ("Broker HTTP retry stack", 1, f"shared by both adapters ({c(B+'common/client_shared.py:106-134')}) — a job done once"),
    ("Socket reconnect", "1 used + 1 unused", f"{c(B+'common/ws_reconnect.py:44')} used; {c(B+'common/streaming.py:9')} has no non-test caller (measured: 0)"),
    ("Venue submit", 1, "see claims table — done once"),
]))
w(f"""
<h3 id="dup">Duplication: little copy-paste inside Python; the duplication is across the language boundary {MEAS}</h3>
<ul><li>Python application code: {M['dup_py']['app']['groups']} duplicate groups, {M['dup_py']['app']['functions']} functions, {M['dup_py']['app']['lines']} lines; 1 group spans two packages. Second method (token stream without comments): {M['dup_py']['app_second_way_token_groups']} groups — agrees.</li>
<li>Python tests: {M['dup_py']['tests']['groups']} groups, {M['dup_py']['tests']['lines']:,} lines (mostly repeated fixtures).</li>
<li>TypeScript application code (regex, approximate): {M['dup_ts_app_regex']['groups']} groups, {M['dup_ts_app_regex']['lines']} lines. Files identical in two places: 0.</li>
<li>What the AST count cannot see: logic re-written in another language (fees, indicators, performance metrics) and same-named near-identical adapter methods (15 method names defined in both broker adapters). {INF}</li></ul>

<h3 id="errors">Error handling: four of five broad handlers do not pass the error on {MEAS}</h3>""")
w(table(["Class", "Python app (AST)", "TypeScript app (regex)", "Total"], ERR_ROWS))
w(f"""<p class="cap">Broad = bare <code>except</code>, <code>except Exception/BaseException</code>, or any TypeScript <code>catch</code> (TypeScript catches are untyped). Python: {pyt} broad of {M['broad_py']['all_except_handlers']['app']} handlers in application code; second count by grep over all Python gives 365 against 364 by AST (one match is inside a string). “Return error value” is a pattern match on the returned expression, so the split between the two return rows is approximate. Most affected files: {c(R+'startup.py')} 24, {c(I+'routes/stream.py')} 18, {c(R+'replay_controller.py')} 15, {c(R+'session_impl.py')} 15. Also 95 promise <code>.catch(</code> calls in TypeScript, not classified.</p>

<h3 id="tests">Tests: 8,095 test functions, CI runs all suites, and 46% of them live in a folder that owns no source {MEAS}</h3>""")
w(table(["Module", "App files", "App lines", "Test functions", "Broad handlers", "Swallowed", "First commit", "Commits", "Identities"], MOD_ROWS))
w(f"""<ul>
<li>Second count: 6,905 Python test functions by AST and by grep (equal); 1,190 TypeScript by regex vs 1,184 by a stricter grep.</li>
<li><code>trading/</code> holds 3,733 test functions and no package; its test files import domain (303 files), execution (160), reactive (136), runtime (122), interfaces (74). Thin package-local suites: runtime 49 tests for 10,869 lines, strategy 18 for 5,069.</li>
<li>CI collects every suite listed in <code>pyproject.toml</code> <code>testpaths</code> and both Node suites. What stops a broken change: the CI gate on push/PR, pre-commit hooks, and a manual pre-deploy script. What does not: there is no deploy step that depends on the gate.</li>
<li>Guard tests hold architecture rules: import boundaries, single execution authority, no cross-package private imports, removed packages stay removed ({c('tests/test_import_boundaries.py')}, {c('tests/test_guardrails.py')}).</li>
</ul>

<h3 id="ai">AI-assisted code: at least 8.1% of commits carry an assistant co-author trailer {MEAS}</h3>
<ul><li>110 of 1,358 commits (two methods agree). This is a lower bound: a commit made with an assistant and no trailer is not counted. 169 commits carry any co-author trailer.</li>
<li>Split by CI: 0 of the 23 commits before the first CI workflow; 110 of the 1,335 after.</li>
<li>Residue: 68 markdown files named as plans, audits, reviews or status (31 under one plans folder); 6 agent-tool config folders at the root; 0 <code>.old</code>/<code>.bak</code> files; 1 root-level script (<code>conftest.py</code>); 58 <code>print</code> calls in Python application code; 15 <code>console.*</code> in TypeScript; 0 emoji log lines; 215 <code>noqa</code>, 175 <code>type: ignore</code>, 25 lint-disable comments; 40 explicit <code>any</code> in TypeScript, 2,057 mentions of <code>Any</code> in Python application files; 0 old versions still imported.</li></ul>

<h3 id="claims">Claims against code: 10 checked, 4 hold, 6 fail</h3>""")
w(table(["Claim", "Where", "Result", "Check"], [
    ("The engine's submit is the only door to the venue", c("README.md:46") + ", " + c(E+"engine.py:1589"), '<span class="pass">Holds</span>', f"Only venue submit outside the broker package is the paper book ({c(R+'paper_book_fill_source.py:312')}); callers of <code>engine.submit</code> are application, replay and CLI. {MEAS}"),
    ("One constant-time key check for gateway and core", c("CLAUDE.md:455"), '<span class="pass">Holds</span>', f"One <code>compare_digest</code> in Python ({c('httputil/src/tradex_http/keys.py:16')}). {MEAS}"),
    ("Both broker adapters share a base and mixins", c("tests/test_guardrails.py:341"), '<span class="pass">Holds</span>', f"{c(B+'dhan/adapter.py:50')}, {c(B+'upstox/adapter.py:58')}. {MEAS}"),
    ("Deleted packages stay deleted", "CI job clean-install", '<span class="pass">Holds</span>', f"No import of the three removed package names in application code. {MEAS}"),
    ("Startup is the only place that wires components", c(R+"startup.py:3"), '<span class="fail">Fails</span>', f"Gateway wires its own services ({c(G+'app.py:239-302')}); a route builds a broker ({c(I+'routes/lake_query.py:248')}). {INF}"),
    ("The sync command is the one path to fetch and store bars", c("CLAUDE.md:124"), '<span class="fail">Fails</span>', f"Also the gap-sync route, {c('trading/scripts/backfill_parquet.py:322')}, {c('scripts/backfill_gap.py:52')}, {c('trading/scripts/reconcile_bars.py:240')}. {MEAS}"),
    ("Lake root is anchored by <code>datalake/paths.py</code>, never relative to the working directory", "CLAUDE.md, Datalake Facts", '<span class="fail">Fails</span>', f"No such path; the module is {c(MD+'paths.py')}, and four call sites use a relative <code>'data'</code> ({c('scripts/backfill_gap.py:26')}, {c(MD+'universe_sync.py:112')}). {MEAS}"),
    ("One INR formatter for UI and BFF", c(X+"backend/services/marketData.ts:150"), '<span class="fail">Fails</span>', "10 other files build their own en-IN formatter (grep). " + MEAS),
    ("The DuckDB service is the guardrailed SQL surface", "CLAUDE.md, Query layer", '<span class="fail">Fails</span>', f"One route file opens 6 DuckDB connections of its own ({c(I+'routes/lake_query.py:454')} …). {MEAS}"),
    ("The Node app is a third-party reference clone, not this project's code", "pyproject.toml, lint exclude comment", '<span class="fail">Fails</span>', "63 commits here, its own CI job, no import of an upstream project. " + INF),
]))
w(f"""<p class="cap">Sampled: 10 claims chosen because they could be tested with a grep. The words “complete(d)” (402 occurrences) and “final” (124) were counted but not checked one by one.</p>

<h2 id="holds">6 · What holds up</h2>""")
w(table(["Worth keeping", "Evidence"], [
    ("Machine-enforced layering", f"16 contracts, 0 violations, 0 ignores, run in CI and pre-commit. {MEAS}"),
    ("One door to the venue", f"A guard test ({c('tests/test_import_boundaries.py:690')}) and the call-site count above. Idempotency → risk → dispatch-intent event → venue → ack event is one pipeline ({c(E+'engine.py:615-1116')})."),
    ("Single-writer tables", f"13 of 13. {MEAS}"),
    ("Durable order intent before the venue call", f"{c(E+'engine.py:874-886')} appends the request event before {c(E+'engine.py:890')}; an unknown outcome trips the kill switch ({c(E+'engine.py:937-975')}). {INF}"),
    ("Atomic lake writes in the storage module", f"tmp → fsync → replace → directory fsync ({c(MD+'parquet_storage.py:433-459')}); corrupt partitions are quarantined, not overwritten. {INF}"),
    ("One broker HTTP stack", f"Retry, limiter, breaker and auth-retry shared by both adapters ({c(B+'common/resilience.py:635')}, {c(B+'common/provider_client.py:199-273')}). {INF}"),
    ("CI that ratchets instead of blocking forever", f"Lint and type baselines can only fall (111 and 0); coverage floor 85% plus per-package floors; clean-install and image smoke jobs. {MEAS}"),
    ("Retirement is real", f"14 top-level directories removed and held out by tests. {MEAS}"),
    ("Releases flow forward", f"0 hand-ported commits; every branch merged. {MEAS}"),
    ("Order confirmation in the UI service", f"The only two functions that submit to the core are reachable only with a server-held single-use token ({c(X+'backend/services/orderProposals.ts:210-215')}). {INF}"),
    ("Gateway config and auth", f"All settings parsed and validated in one file; anonymous mode refused off loopback ({c(G+'config.py:160-238')}). {INF}"),
    ("A working migration pattern", "Recent commits move BFF logic to core routes one feature at a time with parity tests (<code>866f895d</code>, <code>29ba572d</code>, <code>f739f76e</code>, <code>dadca63a</code>). " + MEAS),
]))
w("</div>")

# ---------------------------------------------------------------- proposed
w(f"""<div class="proposed">
<h2 id="target">7 · Proposed architecture: keep the Python layers, add one edge and one contract source, make the Node service thin</h2>
<p>The proposal extends what already passes — the enforced layers — to the three places where the repo still behaves like joined prototypes: the request edge, the TypeScript boundary, and the lake.</p>
<div class="layers">
<div class="layer"><b>5 · Experience</b><span>React UI and a thin BFF: rendering, session UX, streaming. No trading math, no model calls, no state of record. Talks to the edge through one generated client.</span></div>
<div class="layer"><b>4 · Edge</b><span>The HTTP and socket surface for core and gateway routes. Every request passes one middleware stack. Route files contain handlers only.</span></div>
<div class="layer"><b>3 · Composition</b><span><code>runtime</code>: the one place that wires engines to adapters, for the API, the gateway mode and the CLI.</span></div>
<div class="layer"><b>2 · Engines</b><span><code>execution</code>, <code>strategy</code>, <code>analytics</code>, <code>replay</code>, market-data services (history, feed, sync), agent runtime. Each job once.</span></div>
<div class="layer"><b>1 · Adapters</b><span><code>brokers</code>, lake writer/reader, SQLite stores, model gateway. One writer per store.</span></div>
<div class="layer"><b>0 · Domain + contracts</b><span><code>domain</code> types and the wire contracts, defined once in Python and generated into TypeScript.</span></div>
</div>
<div class="side"><b>Governance, at the side (used by every layer, owned by none):</b> identity and API keys · audit trail · rate limits and budgets · model access (provider, model, key, spend) · configuration registry · metrics, request ids, logs.</div>
<h3>The five rules that hold it together</h3>
<ol>
<li><b>Default deny at the edge.</b> Every request and socket passes one middleware stack (identity, request id, rate limit, audit, metrics). Public routes are an explicit list, checked by a test.</li>
<li><b>One writer per store.</b> The lake is written only through the lake writer, which takes the lock itself. A guard test fails on any other parquet write call.</li>
<li><b>Contracts are written once, in Python.</b> Every route has a response model; TypeScript types and the client are generated from the schema; hand-declared wire types fail lint.</li>
<li><b>Math lives in the engine layer.</b> TypeScript renders numbers; it does not compute fees, indicators, sizing or performance metrics.</li>
<li><b>Model output is data until validated.</b> One agent runtime; tool arguments pass a typed schema; SQL is parsed, not filtered; a model or tool failure is an error, not a silent fallback.</li>
</ol>

<h2 id="tflows">Target flows: where each weak point goes</h2>
{T1}{T2}{T3}{T4}

<h2 id="fixes">Problem → fix</h2>""")
w(table(["Problem (existing)", "Fix", "Status"], [
    ("Core API attaches auth per route; passes when no key is set", "App-level default-deny middleware with an explicit public list", f"<b>Already in repo</b> as a pattern: {c(G+'app.py:148-182')}; to apply to the core"),
    ("About eight credential-check sites, three designs", "One edge kit package (grow <code>httputil</code>) used by core and gateway; BFF verifies the same token format", f"<b>To build</b>; primitive exists at {c('httputil/src/tradex_http/keys.py')}"),
    ("No request id, per-route audit, six rate limiters", "Edge kit carries request id, audit event and one limiter", f"<b>To build</b> on {c('domain/src/tradex_domain/rate_limiting.py')} (already in repo)"),
    ("Lake has 10+ writers, lock taken by 3 call sites", "Take the lock inside the storage upsert / converge; turn clean and rename scripts into writer operations; one root resolver", f"<b>To build</b>; lock exists at {c(MD+'sync_service.py:92-114')}"),
    ("43 wire types declared twice; 26 hand-written fetch sites", "Response models on all routes; generate TypeScript types and client", f"<b>To build</b>; zod schemas exist for 4 areas in {c(X+'shared/schemas.ts')}. <b>To prove:</b> that every route can carry a response model (several return plain dicts)"),
    ("Fees, indicators, sizing and metrics computed in TypeScript", "Move to core routes one feature at a time, parity-test, delete the TypeScript copy", "<b>Already in repo</b> as a running migration (<code>866f895d</code>, <code>29ba572d</code>, <code>dadca63a</code>); <b>to prove</b> parity for fees and sizing"),
    ("Two agent loops; model arguments reach constructors unvalidated", "Keep the core loop (allowlist, order-capable filter, persisted events); typed argument schemas; BFF calls it", f"<b>Already in repo:</b> {c(I+'agent/server.py:55-91')}; schemas <b>to build</b>"),
    ("SQL guard is lexical", "Parse the statement; read-only connection; allowlist on the parsed tables", "<b>To prove</b> (parser coverage of the dialect in use)"),
    ("Two feed stacks and three history routes", "Gateway becomes the single feed and history service; core subscribes to it", f"History: <b>to build</b> on {c(G+'history.py:102')}. Feed: <b>to prove</b> — the order path must not depend on a second process for risk-critical prices"),
    ("Kill switch, sessions, job status in process memory; no event log by default in paper", "Persist kill-switch trips as events; default event-store path in every mode", f"<b>To build</b>; event store exists at {c(E+'sqlite_event_store.py')}"),
    ("Client-writable intraday state; UI overwrites server on load", "Server-owned state with revision check; client sends intents", f"<b>Already in repo</b> as a mechanism: revision compare-and-set in the core entity store (commit <code>05ac6b92</code>)"),
    ("82% of broad handlers swallow", "Ratchet the count, as lint and types already are; start with the four largest files", f"<b>To build</b>; ratchet pattern exists at {c('scripts/ruff_ratchet.py')}"),
    ("No deploy step tied to CI; release branch not on the remote", "Push main; tag-driven release job that runs the existing pre-deploy gate and publishes images", f"<b>To build</b>; gate script exists at {c('scripts/predeploy_gate.sh')}"),
    ("46% of tests live away from the code they test", "Move suites beside their packages as each package is touched", "<b>To build</b> (mechanical)"),
    ("No layer rule for TypeScript", "Lint rule: UI and BFF import only <code>shared/</code> and generated contracts", "<b>To build</b>"),
]))
w(f"""
<h2 id="layout">Target layout: one home for shared code, one version of each component</h2>
<pre><code>domain/            types, events, protocols                      (unchanged)
contracts/         wire models — the only place a request or response is defined
                   └─ generated/ts   emitted for the UI and BFF; never edited by hand
edge/              middleware stack: identity, request id, limits, audit, metrics   (from httputil)
brokers/           adapters, one HTTP stack, one reconnect loop                     (unchanged)
market_data/       lake writer (owns the lock), lake reader, history, feed, sync
execution/ strategy/ analytics/ replay/                                           (unchanged)
agent/             one loop, tool registry with typed arguments, model gateway      (from interfaces/agent)
runtime/           composition root for api, gateway mode and cli
interfaces/        route handlers only; gateway routes become a second app on the same edge
apps/web/          React UI                                   (from vibe-trading/frontend)
apps/bff/          thin BFF: sessions, streaming, static      (from vibe-trading/backend)
ops/               deploy, scripts that call package entry points, runbooks
&lt;package&gt;/tests/   each suite beside its package              (from trading/tests)</code></pre>

<h2 id="migration">Migration path: three steps, features move one at a time</h2>
<p><b>What keeps running meanwhile:</b> all three services as they are. The TypeScript math, the BFF agent loop and the per-route auth receive critical fixes only; new work lands on the target side. A feature moves in four moves the repo already uses: add the core route, parity-test against the old path, switch the caller, delete the old path.</p>""")
w(table(["Step", "What changes", "Maintenance cost", "Speed of new features", "Compute / AI cost"], [
    ("<b>1 · One edge, and a release that depends on the gate</b>", "Edge kit with default-deny identity, request id, one limiter, audit event; adopt in core, then gateway. Push main; add a tag-driven release job that runs the existing gate. Add a guard test for the public-route list.", "Down: about eight credential-check sites become one; six limiter families start converging", "Neutral at first; a new route no longer needs auth wiring", "None"),
    ("<b>2 · Contracts once</b>", "Response models on every core and gateway route; generate TypeScript types and client; replace the 26 fetch sites and the 43 redeclared types as each screen is touched; lint against hand-declared wire types.", "Down: one edit per field instead of up to three", "Up: a new field reaches the UI by regeneration; the 4-module field change shrinks to contract + source", "None"),
    ("<b>3 · One writer, one home for math, one agent runtime</b>", "Lock inside the lake writer and one root resolver; continue the port of fees, indicators, sizing and metrics to core routes; BFF chat calls the core agent loop with typed tool arguments and one model gateway.", "Down: three fee models → one; two agent loops → one; scripts become thin callers", "Up: a new indicator or tool is written once", "AI cost becomes measurable and capped in one place; removing the silent model swap makes spend predictable. Slightly more core CPU as math moves server-side"),
]))
w("</div>")

# ---------------------------------------------------------------- footer
w(f"""
<h2 id="footer">8 · Definitions, scope and how to rerun</h2>
<h3>Definitions used</h3>
<ul>
<li><b>Source file:</b> tracked <code>.py</code>, <code>.ts</code> or <code>.tsx</code> file.</li>
<li><b>Test file:</b> in <code>tests/</code> or <code>__tests__/</code>, or named <code>test_*</code>, <code>*_test.*</code>, <code>*.test.*</code>, <code>*.spec.*</code>. By this rule three manual scripts named <code>test_*.py</code> under <code>trading/scripts</code> count as test files.</li>
<li><b>Application code:</b> source files excluding tests, anything under a <code>scripts</code>, <code>benchmarks</code>, <code>deploy</code> or agent-tool folder, build configs, and root-level files.</li>
<li><b>Route:</b> an HTTP or socket handler registered with the framework, outside test files.</li>
<li><b>Broad handler:</b> bare <code>except</code>, <code>except Exception/BaseException</code>, or a catch with no type filter.</li>
<li><b>Swallowed error:</b> a broad handler that neither re-raises nor returns an error to the caller; classified as re-raise, return default, log and continue, or silent.</li>
<li><b>Duplicate:</b> two or more functions of 8+ lines with identical AST bodies after removing docstrings; stubs excluded.</li>
<li><b>Hand-ported change:</b> a commit on the release branch whose patch-id matches a commit on another branch that was not merged from it.</li>
<li><b>Weak point:</b> a step whose result depends on a prompt, model-written code or queries, a feature switch, a manual action, a swallowed error, or a check a caller can skip.</li>
<li><b>Measured / Inferred:</b> counted by a script in the scratch folder / concluded from reading the cited lines.</li>
</ul>
<h3>What was read, sampled or not read</h3>
<ul>
<li>Read: commit <code>6f889923</code> (2026-12-10) exported with <code>git archive</code>; 150 uncommitted working-tree changes were not judged. No fetch or pull was made; the remote may differ.</li>
<li>All {M['files']['source']:,} source files were parsed or scanned by the scripts. Python by AST (0 parse failures). TypeScript by regex and brace matching, because no TypeScript parser is installed in the checkout and nothing was installed; TypeScript counts are approximate.</li>
<li>Flows were traced by reading, by three read-only helper passes over the export; a sample of their file:line claims was re-checked by hand (all matched). Not traced line by line: the second broker's socket backend, event-store recovery, the lake simulator internals.</li>
<li>Nothing was run: no application, tests, installs or builds. Coverage and test-pass figures quoted in CI comments are therefore unverified and are not used.</li>
<li>Docs, READMEs and comments were used only as claims to test (§5, claims table).</li>
<li>Not verified, and excluded from the verdict: remote state and branch protection; whether pull requests are used; runtime behaviour of auth with a token set; whether both token managers can point at one file; the per-broker rate table claim.</li>
<li>No individuals, addresses or secrets are named; authorship is reported as shares.</li>
</ul>
<h3>How to rerun</h3>
<pre><code>S=&lt;scratch folder&gt;                      # outside the repository
git -C &lt;repo&gt; archive HEAD | tar -x -C $S/snap
python3 $S/scripts/measure.py   $S/snap $S/out   # files, routes, handlers, duplicates, imports, env, tests, residue
python3 $S/scripts/stores.py    $S/snap $S/out   # tables, writers, layer contracts vs edges
python3 $S/scripts/ts_routes.py $S/snap          # Express routes incl. multi-line
python3 $S/scripts/ts_types.py  $S/snap          # TypeScript types declared twice
python3 $S/scripts/env2.py      $S/snap $S/out   # second settings count
bash    $S/scripts/githist.sh   &lt;repo&gt;           # history, trailers, drift, hand-ports (read-only git queries)
python3 $S/scripts/build_report.py $S/out $S/architecture-review.html</code></pre>
<p class="cap">Outputs behind every number are in <code>out/</code>: <code>measure.json</code>, <code>routes.json</code>, <code>broad_handlers.json</code>, <code>ts_catch.json</code>, <code>duplicates.json</code>, <code>import_edges.json</code>, <code>env.json</code>, <code>stores.json</code>, <code>githist.txt</code>.</p>
</main><script>function v(x){{document.body.dataset.view=x;bE.setAttribute('aria-pressed',x=='existing');bP.setAttribute('aria-pressed',x=='proposed');scrollTo(0,0)}}
addEventListener('hashchange',()=>{{const e=document.getElementById(location.hash.slice(1));if(e&&!e.offsetParent)v(e.closest('.proposed')?'proposed':'existing'),e.scrollIntoView()}})</script></body></html>""")
open(DEST, "w").write("".join(P))
print("wrote", DEST, len("".join(P)), "bytes")
