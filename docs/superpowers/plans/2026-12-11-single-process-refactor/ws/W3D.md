# W3D — Event envelope and stream (consolidated brief)

Sources merged: master plan §5 W3D, `corrections.md` Part 1 + Part 2 (Part 2 wins, esp. R2–R4 replay-guard
co-ownership, R8 gate move, R10 queries/stop, R6 live table), `review.md` §A/§B/§C/§D,
`verify/routes-python.md` (17 inbound types, stream fates), `verify/interfaces.md`,
`verify/data-gateway.md` (stream parts), `verify/tests.md` (no tests owned). D8: wave 3c = W3C+W3D only.

## Wave / gate / merge order / live trading

| Item | Value |
|---|---|
| Wave | **3c**, parallel with W3C only. Consumes W3A's drivers (3b) and W3B's feed/aggregator (3a). |
| Merge order | **W3C, then W3D** (master §4) — W3D's day-state query reads W3C's machine. |
| Gate to leave 3c (master §4) | Taped paper day replays to the same journal hash; restart mid-day passes; cancels/reductions legal in every day state. |
| Gate tests (R8/R9, 3c) | `test_replay_does_not_block_live_orders` (**moved here from 3b**, R8/R9 — the guard it exercises is removed by this workstream); `test_cancel_and_reduce_legal_in_every_day_state` (joint gate: W3C owns day legality, W3D owns removing the process-wide block). |
| Live trading (R6/D7) | **No live orders in 3a–3b or before the 3c gate; yes at the 3c tag** after gate + owner's out-of-sandbox run. Between 3a and 4c the Node desk is paper-only but still needs quotes/bars/depth — served by W3B T10's core `/v1/*` compat router (R6, consumed; deleted in 4c). |

## Files (from `file-manifest.csv`: 7 rows — 7 modify · 0 delete · 0 move)

| Directory | Modify | Files |
|---|---|---|
| `interfaces/src/tradex_interfaces/` | 4 | `contracts.py` (W1E → **W3D** → W4A), `models.py` (W3D → W4A), `replay_guard.py` (W1E → **W3D** → W4A), `fastapi_app.py` (**INT → W3D → W4F**) |
| `interfaces/src/tradex_interfaces/routes/` | 3 | `orders.py` (W1E → **W3D** → W4A), `stream.py` (W3D → W4F), `stream_indicators.py` (W3D) |
| **Total** | **7** | |

- `startup.py` / `session_impl.py`: **not owned by W3D in any wave** (orders W1A→W3B→W3A→W3C and
  W3A→W3C respectively). W3D consumes the session the W3C/W3A wiring produces; it does not edit them.
- New files from T1's split (connection / subscription registry / serializer modules) are created
  inside the owned `routes/` directory (master §2: new files inside owned directories; a new route
  module is created by its workstream and **registered by the integrator**). No manifest row exists
  for them yet (new files have no rows — INT regenerates the manifest at merge).
- **W3D owns no test files** (verify/interfaces E2, verify/tests.md: 52 `interface/` tests import
  W3D's files; owners are W1E/W4A/W4F, 85 files). Per corrections "What no overlap means", W3D never
  edits a test it does not own; broken non-owned tests are listed in handoff for the integrator /
  test owner at merge.

## Consumes / Produces

### Consumes

- `ReplayRun` + drivers from W3A (`replay/src/tradex_replay/drivers.py`: `play/pause/set_speed/seek`,
  run id) — replay commands are REST over this surface, not socket side-effects.
- Pipeline/domain events to serialize (one envelope for live and replay — T2), incl. `quote`/`depth`
  (emitted today at `routes/stream.py:464,490`; corrections envelope row adds both types).
- W3B (3a): `FeedService`, the one-per-(instrument,timeframe) `BarAggregator` owned by the feed,
  and the `bar_aggregator` journal-allowlist alias (corrections C2). Stream-side aggregator sites
  are W3D's to switch in 3c (verify/data-gateway: `stream.py:906,1104`).
- W3C (same wave, merges first): `TradingDayMachine` state for the day-state query.
- Wire facts (verify/routes-python): 17 inbound socket message types — `subscribe`, `unsubscribe`,
  `subscribe_orders`/`unsubscribe_orders` (fate delete (P): order/fill/position always on stream),
  `subscribe_bars`/`unsubscribe_bars`, `indicator-sub`/`indicator-unsub`, `replay-start/-pause/-resume/
  -speed/-step/-seek/-stop` (hyphenated wire names; six are constants in
  `domain/constants.py:310-315`), `stats` (undecided), `feed_status`. Outbound today: `quote`, `depth`,
  `fill`, `position`, `order`, `bar`, `indicator`, `replay-error`, acks, `error`.

### Produces

- `Envelope(v: int, stream: str, seq: int, type: EventType, ts_event: datetime, ts_emit: datetime,
  source: Literal["live","paper","replay","backtest"], payload: dict)` (master §5 signature, unchanged),
  with `EventType` extended by `quote` and `depth` (corrections). One schema for live and replay (T2).
- Socket `/stream?stream=<id>&from_seq=<n>`; `GET /snapshot?stream=<id>` (snapshot is read-only, T4).
- Replay commands as REST: `POST /runs`, `POST /runs/{id}/clock` (pause/resume/speed/step/seek —
  verify/routes-python fates for `replay-pause/-resume/-speed/-step/-seek`), **plus a replay stop
  command** (`replay-stop` at `stream.py:749` has no REST counterpart today — routes-python gap;
  assigned to W3D by R10). Exact stop route shape is **OPEN-1** below.
- Day-state and job-status queries (R10 assigned design requirements to W3D; review §A §7 had no task):
  day-state reads W3C's machine. Note the existing `GET /api/lake/gap-sync/status`
  (`routes/lake_query.py:2193`, owner W1E/W4A) is already fated "keep (as the job-status query)" —
  W3D's job-status is for **runs**; do not edit `lake_query.py`.
- Replay-guard removal: `replay_guard.py` process-wide guard (`ReplayGuard`, one run id process-wide,
  `replay_guard.py:6,21-23`) removed from `routes/orders.py` (`:126-141,208,252,287,384`),
  `routes/stream.py` (`:83,322-327,1284`) and `fastapi_app.py` (`:45,212,227-228,402` — W3D co-owns
  it INT → W3D → W4F). Manifest final action for `replay_guard.py` is modify; the class's removal is
  the 3c action, test `test_replay_does_not_block_live_orders` is the gate. W3A T4 no longer deletes it.

## Tasks

- [ ] **T1 — Split `stream.py`** into connection, subscription registry and serializer (master T1;
      new modules in owned `routes/`, registered by INT). **OPEN-2 must be resolved first** (below):
      how a client selects instruments/series/indicators and how `seq` stays gap-free per client is
      undefined in the plan (verify/interfaces conflict 4) — the registry design depends on it.
- [ ] **T2 — One envelope for live and replay**, incl. `quote`/`depth` types (corrections).
      Test: `test_replay_and_live_streams_validate_against_one_schema`.
- [ ] **T3 — Snapshot + resume from `seq`; a gap forces re-snapshot.**
      Test: `test_resume_from_seq_has_no_gap`. (Depends on OPEN-2 for per-client `seq`.)
- [ ] **T4 — Snapshot is read-only:** `_snapshot` must not call `session.broker.set_quote(...)`
      (`stream.py:1238`, placeholder-100.0 path :1189). Test: `test_snapshot_does_not_write_quotes`.
- [ ] **T5 — Remove the process-wide replay guard** (R2–R4 co-ownership of `replay_guard.py` +
      `routes/orders.py`; `stream.py`/`fastapi_app.py` uses above). Also removes the below-root
      `mode == "replay"` read at `routes/orders.py:131` (session stored mode read below the root —
      verify/runtime-replay Mode branches; review §A §4 guard). Gate test (3c, R8):
      `test_replay_does_not_block_live_orders`. Existing `trading/tests/interface/test_replay_guard.py`
      is **not W3D-owned** (W1E/W4A/W4F) — list in handoff for its owner/integrator.
- [ ] **T6 — Day-state query, run job-status query, replay stop command** (R10). No named tests in
      sources — gate: `test_replay_does_not_block_live_orders` (stop must release/release-not-block
      semantics proven there) + owned-surface tests listed in handoff. Exact stop route **OPEN-1**.
- [ ] **T7 — Stream aggregator sites switch to the feed-owned aggregator.** Remove per-socket
      `BarAggregator` constructions at `stream.py:906,1104` and the `bar_aggregator` imports at
      `:115,904,1102`; consume W3B's one-instance-per-(instrument,timeframe) owned by `FeedService`
      (verify/data-gateway Bar aggregation; W3B T5 in 3a cannot reach these sites). No named test —
      gate: 3b aggregator-parity gate (R8, four batch aggregators agree — W3A T13) + T2 test.
- [ ] **T8 — Datalake root at call time:** replace import-time `DATALAKE_ROOT` uses at
      `stream.py:197,1200` and `stream_indicators.py:146` with the W1B `datalake_root()` resolver
      (verify/data-gateway: sites go stale after W1B T2). No named test — gate:
      `test_root_follows_env_set_after_import` (W1B's test, consumed).
- [ ] **T9 — Stream candle serializer on the envelope:** `stream.py:853-857` bar frame and
      `stream_indicators.py:164,725` (+ reverse `:110-119`) serialize through the one envelope
      `candle` payload (verify/interfaces M4). Other copies (`chart.py`, `agent/tools.py`,
      `market_data.py`, `lake_query.py`) are other owners' files — **Deferred** to them; W3D's scope
      is the stream copies only.

**OPEN items (needed resolution before the dependent task starts — integrator):**

- **OPEN-1 — Replay stop route shape.** Sources name `POST /runs` and `POST /runs/{id}/clock` but no
  stop route (routes-python: "`replay-stop` … the plan names no route for stop"). Needed: INT fixes
  the stop command's path/shape (clock-command vs dedicated stop) before T6.
- **OPEN-2 — Subscription/selection contract.** `/stream?stream=&from_seq=` selects a run, not
  instruments; today the client names instruments, bar series, indicator specs. How selection works
  after the change and how `seq` stays gap-free per client (verify/interfaces conflict 4; review §B)
  is undefined. Needed: INT contract decision before T1/T3. Do not invent a scheme in code.
- **OPEN-3 — Two version fields** (`VersionedResponse.schema_version` at `contracts.py:65` vs envelope
  `v`; verify/interfaces conflict 5) and **two meanings of "run"** (`/api/agent/runs/{run_id}` vs
  planned `/runs/{id}`, conflict 6), and the **agent SSE second stream** (`routes/agent.py:261,327`,
  conflict 7; fate in routes-python is keep). W3D owns `contracts.py`/`models.py` but no source
  resolves these. Needed: INT/owner ruling (rename, coexist, or fold agent events into the envelope
  — the last is W4D/W4E scope). Envelope *versioning* ("both versions served") is **Dropped**
  (owner scope table: UI and backend ship together) — that part is decided.

## Shims

Shim rule (R2–R4): leave a re-export at the old path when an importer is outside ownership; list each
shim in handoff; importer owner removes the use in its wave; INT deletes at last use, latest 4c.

- **Consumed from W3B (3a) and removed here:** `tradex_runtime.bar_aggregator` alias (journal
  allowlist string `sqlite_event_store.py:422-424` must keep resolving — corrections C2) and the
  moved-feed imports at `stream.py:115,904,1102`, `fastapi_app.py:362,376`
  (`tradex_runtime.market_feed`, deleted by W3B — R shim rule names these exact sites for W3D/INT).
  W3D switches its own uses in 3c (T7); shim deletion is INT's.
- **Left by W3D:** old `/ws/stream` socket path (`fastapi_app.py:467`, body `ws_stream` at
  `stream.py:222`) — routes-python fates it "moves under stream envelope → `/stream?...`". Keep an
  alias to the new handler until W4E (4b) adopts `/stream`; INT removes it at latest 4c. List in handoff.
- `interfaces/_helpers.py:59-77` imports the moved feed supervisor (W1E/W4A file) — not W3D's to edit;
  listed in handoff per R shim rule (covered sites named there).

## Review disposition

| Review item (section) | Disposition |
|---|---|
| §A §7: versioning (two versions served), day-state + job-status queries, replay **stop** — no task | Versioning **Dropped** (owner scope table). Queries + stop **Fixed R10** → W3D T6 (exact stop shape OPEN-1). |
| §A §4: no guard for "no `mode ==` below the root" though `routes/orders.py:131` reads `mode == "replay"` | **Fixed** brief T5 (orders co-owned in 3c; gate test R8). A standalone lint guard remains INT's if wanted — not assigned in sources. |
| §B runtime-replay: replay-guard table (definition/uses in `orders.py`, `stream.py`, `fastapi_app.py`, `replay_controller.py`); W3A T4 owns none | **Fixed** corrections (guard → W3D) + **R2–R4** co-ownership; `replay_controller.py` acquire/release side is W3A's (3b drivers). |
| §B runtime-replay: mode branches (`session_impl` stored mode read at `orders.py:131`) | **Fixed** brief T5. |
| §B data-gateway: bar aggregation — two sites are `stream.py:906,1104` (W3D 3c); W3B T5 cannot reach them; four batch aggregators must agree, no parity test | **Fixed** brief T7 (stream sites) + R8 3b parity gate (W3A T13). |
| §B data-gateway: datalake-root import-time constant stale at `stream.py:197,1200`, `stream_indicators.py:146` | **Fixed** brief T8 (gate: W1B test). |
| §B data-gateway cross-ownership: `_helpers.py:59-77`, `fastapi_app.py:362,376`, `stream.py:115,904,1102` import what W3B moves in 3a; no shim rule | **Fixed R shim rule** — see Shims (W3D removes its own in 3c). |
| §B interfaces conflict 3: envelope lacks `quote`/`depth` (`stream.py:464,490`) | **Fixed Cx** envelope row → T2. |
| §B interfaces conflict 4: `/stream?stream=&from_seq=` selects a run; instrument selection + gap-free `seq` per client undefined — "a hole in W3D's contract" | **OPEN-2** — needed resolution recorded above; blocks T1/T3 design. |
| §B interfaces conflicts 5–8: two version fields; two meanings of "run"; agent SSE second stream; no stop command | Stop **Fixed R10/T6**; 5/6/7 **OPEN-3**. Conflict 10 (W1E T8 vs W2C T4 tie-break) is not W3D's. |
| §B interfaces E2: W3D owns 5 files [now 7] and no tests while 52 interface tests import them; stream tests owned W1E/W4A/W5C | **OPEN** (handoff mechanism) — manifest confirms 0 test rows for W3D (85 interface tests W1E/W4A/W4F). Needed: integrator/test-owner fixes at merge per corrections no-overlap rule; W3D lists affected tests (incl. `test_replay_guard.py`). |
| §B interfaces M4: candle serialized six ways; W3D owns stream copies, others W1E/W4A/W4D | **Deferred** — brief T9 (stream copies only); rest to file owners. |
| §B routes-python "(P)" fates (duplicate account/search/book/screener routes, `stats` message) have no owner decision | **OPEN** — `GET /api/charts/book` merge into `GET /snapshot` (P) touches W3D's snapshot surface; `stats` (`stream.py:751`) undecided. Needed: owner decision before T1/T3 freeze those surfaces. Other (P) routes are W1E/W4A files. |
| §C6: W3A T3 `test_replay_does_not_block_live_orders` in 3b, guard goes in 3c | **Fixed R8/R9** — test moved to 3c gate (above). |
| §C3: replay guard "moves to W3D" → files were W1E/W4A (checker would reject) | **Fixed R2–R4** — W3D co-owns `replay_guard.py` + `routes/orders.py` in manifest order. |
| §B interfaces C5/C6/C7 cross-ownership (shims; T3 needs guard files; no home for new route modules) | C5 **Fixed R shim rule**; C6 **Fixed R8**; C7 **Fixed** master §2 (create in owned dir, INT registers) + `fastapi_app.py` co-ownership. |
| §D2: waves 3a→4c live desk loses gateway data source; nobody owns the gap | **Fixed R6** — W3B T10 compat router + INT base-URL repoint (consumed, not W3D tasks); Node desk paper-only (live table above). |
| §F: envelope versioning "both versions served" | **Dropped** (owner scope table). |

## Handoff checklist (master §2)

- [ ] Worktree isolation: `git worktree add ../wt-W3D -b refactor/W3D <3b-tag>`, `uv sync --frozen`,
      assert imports resolve inside the worktree before any test run. (Parallel with W3C; merge after it.)
- [ ] Red/green per task T1–T9: failing test first where a named test exists
      (`test_replay_and_live_streams_validate_against_one_schema`, `test_resume_from_seq_has_no_gap`,
      `test_snapshot_does_not_write_quotes`, `test_replay_does_not_block_live_orders`), see fail,
      implement, pass, commit. OPEN-1/OPEN-2 resolved by INT **before** T6/T1 respectively — if not,
      report BLOCKED, do not invent the contract.
- [ ] Before hand-off: `check_ownership.py W3D <base>`; `.venv/bin/lint-imports`;
      `ruff_ratchet.py` + `mypy_ratchet.py` (no rise); `pytest` over owned source exercised via the
      interface tests it must not edit (`trading/tests/interface/test_ws_*`, `test_replay_*`) +
      `tests/golden -q -m "not live"` — listing every non-owned failure + reason in handoff for
      integrator/test-owner (corrections no-overlap rule; W3D owns no tests).
- [ ] Fresh reviewer reads the diff against this brief's Consumes/Produces block.
- [ ] Handoff lists: shims left (`/ws/stream` alias) and consumed (bar_aggregator alias uses removed);
      OPEN-1/2/3 status; affected non-owned tests (`test_replay_guard.py` first); `stats` message fate.
- [ ] Stop conditions: import-contract failure, golden hash change without listed reason, or a needed
      file owned by another workstream in 3c (e.g. `routes/chart.py`, `agent/*`) → report to
      integrator, do not work around. Auth in `stream.py`/`fastapi_app.py` stays untouched (D10) —
      the socket's existing key checks are not removed by this workstream.
