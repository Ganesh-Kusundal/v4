# Brief check — ws/*.md against review.md (2026-12-11)

Generated after the six parallel brief agents reported. Each brief was checked for:
existence, the seven required sections (wave/gate, files, consumes/produces,
tasks, shims, review disposition, handoff), manifest row counts vs
`file-manifest.csv`, and stale items (W5C move tasks, `httputil`/core-auth
deletion tasks, "both versions served", unqualified every-indicator gates).

## Result

- **30/30 briefs present** (W0, W0V, INT, W1A–E, W2A–D, W3A–G, W4A–F, W5A/B/D,
  W6A, W6B). No `W5C.md` (dropped per D9). No extra files.
- **Sections:** every brief has all seven required sections (W6B has an eighth).
- **Manifest counts match** the CSV in every brief spot-checked and reported
  (e.g. W1A 160, W1B 85, W1D 124, W2A 72, W2B 316, W3A 187, W3B 208, W3D 7,
  W4A 138, W4C 57, W4E 280, W4F 278 incl. inherited rows, W5B 257, W5D 221;
  W0/W0V/W6A/W6B = 0 existing rows, all new).
- **Stale scan clean:** no W5C move task, no `httputil` or core-auth deletion
  task (all hits are explicit "not deleted" statements per D10), no
  both-versions-served plan, wave-6 items marked wave 6 (D8).

## OPEN items carried in the briefs (need a ruling, not a rewrite)

### INT rulings before the named wave

| # | Item | Blocks |
|---|---|---|
| 1 | Contract-suite home: `trading/tests/contracts/**` is INT-owned in the manifest, but W1D T3 assumes a brokers-owned suite; no `tests/contracts/` rows exist | W1D T3 |
| 2 | `agent/schemas.py` (W4D-only) needed by W1E T4 — co-ownership | W1E T4 |
| 3 | Replay-stop route shape unnamed (`replay-stop` at `stream.py:749`) | W3D T6 |
| 4 | Subscription/instrument-selection contract + per-client gap-free `seq` undefined | W3D T1/T3 |
| 5 | Two version fields, two meanings of "run", agent SSE as second stream | W3D, W4E, W4D |
| 6 | Market-overview service owner (D1 keeps the route; service unowned) | W4A T8 |
| 7 | Server monthly/annual returns + drawdown payload for `tearsheet.ts` deletion has no backend task | W4E, W4A |
| 8 | `POST /api/lake/candles` fate (serve via `HistoryService` or delete) | W3B |
| 9 | `allow_short` default disagreement (`RiskConfig` False vs `RiskManager` True) | W2D T2 |
| 10 | `build_indicator(spec)` needs resolved params — `(spec, params)` vs bound spec | W2B T2 |
| 11 | `IndicatorValue` fit for multi-output/marker indicators (W2A to confirm) | W2B T2 |
| 12 | Five no-importer analytics modules (`breadth`, `footprint`, `orderflow`, `volume_profile`, `volatility`): delete vs test-only | W2B |
| 13 | Paper protective exits: T10 same-journal test cannot pass gap-through-stop day unless paper fill source gets the T12 model | W3A T10 |
| 14 | `default_persistence_path` lacks `runtime_dir`; `JournalUnavailable` home unsettled; `OrderGate` vs `Session.order_gate` naming | W1A |
| 15 | W4F still listed on 85 `trading/tests/interface/**` rows D10 says it won't touch; `deploy/compose.yml` untouched yet still defines Node+gateway services (not in D2 list) | W4F/INT |
| 16 | INT merge edits land in files INT does not own (`startup.py:1192`, `routes/chart.py:259`, `events.py`, allowlist) — checker exception mechanism unstated | INT, waves 2b/3b |
| 17 | End-of-wave-1 fixture capture writes into W0's `tests/golden/` (INT not granted) | INT/W0 |
| 18 | Stale `datalake_root()` importers (5 non-W1B files) + `FUND_STORE_DIR` second root: no switching task | W1B |
| 19 | Read-only `cli_lake` ops for `datalake_stats.py`/`audit_symbol_resolution.py` unassigned; new `cli_lake.py` sits outside W1B's granted dirs | W1B |
| 20 | Dead frontend path `GET /api/reports/:id` unassigned (only C9's confirm path was) | W1C/W4E |

### Owner decisions

| # | Item |
|---|---|
| 21 | Routes-python "(P)" duplicate-route fates (`/account`, `/search`, `/book`, `stats`, `/snapshot`) — no owner decision |
| 22 | Intraday journal entries (Node): import into Python journal or drop at cut-over |
| 23 | Agent session store: migrate Node sessions or start empty; provider-key store location |
| 24 | Which MCP server survives (duckdb service vs agent MCP) |

### Wave-gate acceptances (name the test or accept none)

| # | Item |
|---|---|
| 25 | Four batch aggregators must agree on one tape (R8 3b gate) — no exact test name in sources |
| 26 | No named test for a blocked `DayTransitionBlocked` transition (W3C T1 gate is T3+T4) |
| 27 | Stage-rejection event / "no `mode ==` below root" guard has no owning task (W3A/W4A) |
| 28 | Design §2 "limits loaded once per trading day; a change is an event" — no owner/wave (also flagged by W2A/W2D) |

### Wave 6 / deferred (no action until then)

- W3F build threshold from W0 T5 baseline; W6A zero manifest rows + no acceptance
  tests yet (sub-plan must supply); W6B notice source/coverage unverified —
  un-deferral needs the source check + owner lift (brief states approach and
  the survivorship-biased label in the meantime).

## Verdict

Briefs are executable as written: every task traces to master plan §5/§0.3/§0.4/§0.5
or a corrections row, every review §A/§B/§C/§D/§F item touching a workstream has a
disposition in that brief, and the 28 OPEN items above are rulings for INT/the
owner at the named wave gates — none blocks Stage L0 or wave 0.
