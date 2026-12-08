# 0007 testing and completeness gates

This file makes the blueprint testable. Spec 0007 is comprehensive as architecture; it becomes comprehensive as an implementation plan only when each phase is decomposed into superpowers tasks with failing tests first. The Intraday Edge plan (`docs/superpowers/plans/2026-12-06-intraday-edge-rebuild.md`) already follows that rule. Phases P1 to P6 below must be decomposed the same way before coding starts on each phase.

## Authoring rule for every task

For every task in every phase:

1. Write the failing test first, with the spec AC and flow id in the test name or a comment.
2. Run it and record the expected failure.
3. Implement the smallest change that passes.
4. Run the target suite, the neighbouring suites, and lint or ruff for touched files.
5. Commit only when green. A shipped mistake in fees, orders, restrictions, or persistence gets an independent reviewer subagent even under native execution.

No task is done on a manual look alone when an automated assertion can express the behaviour. Manual and live checks are additional evidence, not substitutes.

## Test layers and where each lives

| Layer | Tool and command | What it proves |
|---|---|---|
| Pure unit | Backend `node:test` via tsx. Frontend Vitest once P0 wires it. Python `pytest` for core units. | Session day, VWAP, ORB, ATR, beta, pace, fees, sizer rounding, gate logic, journal analytics, tool safety tables |
| Parity | Fixture vectors generated from Python, asserted in TypeScript; Python golden suites for the core side | VWAP and ATR against `tradex_analytics`, fees against `tradex_execution.fees`, backtest metrics against `BacktestEngine`, breadth and screener counts against lake fixtures, options Greeks against gateway marks where present |
| Contract and mock HTTP | Backend suites mock `globalThis.fetch` by URL family (gateway `:8100`, core `:8000`, news wires) following existing `*.gateway.test.ts` patterns. Python route tests use FastAPI test clients under `trading/tests/interface/`. | Budgets and timeouts, provenance and unknown states, 409 revision conflicts, tri-state restrictions, proposal token single use, core refusal passthrough, health degradation |
| Frontend component | Vitest plus Testing Library once declared. Existing ~108 test files are the starting inventory. | Page states (loading, unknown, stale, error, conflict banner), gate cards, confirm panel, chat tool trail and mandate cards, OpenUI widget data binding |
| Persistence and restart | Integration cases that write through the real route then restart only the Node layer (or swap the store double for core SQLite in Python tests) and read back | AC-4 survival for sessions, goals, runs, settings, intraday workspace. SSE attach and reconnect after restart |
| Live stack smoke | Stack script up, then scripted curl assertions plus a browser checklist per touched page. Read only probes unless state snapshot and restore is used. | AC-1 boot and plane down behaviour, real gateway bars and news shapes, lake route parity against bridge outputs on the same window |
| Security and negative | Targeted cases in the suites above | Upload path confinement, SQL read only guardrails, SSE ticket requirement when auth configured, keys never serialised to browser payloads, proposal token expiry and reuse refusal, pair rule refusal, cooldown blocks propose |
| Budgets and performance guards | Mocked latency cases plus live smoke timing notes | 1200 ms class budgets, series race behaviour, batch caps (quotes 500), screener enrichment partial results. No load test is promised; budget behaviour is the contract |

## AC traceability (each AC needs at least one automated test, plus smoke where noted)

| AC | Automated proof | Smoke or fixture proof |
|---|---|---|
| AC-1 Boot and health | Health aggregate suites already exist (gateway down degraded case). Add core down and all down cases in P0. | Cold boot script run with timing recorded |
| AC-2 One data path | Bridge versus core route parity suite on identical lake windows (momentum, breadth, SQL guardrail refusals, intraday screener rows) | Live gateway probes for bars, news, resolve, depth zero book |
| AC-3 Quant single truth | Backtest parity fixture (lab and agent tool against core), correlation parity fixture, breadth count fixture, options Greeks comparison where gateway supplies them | Deleted TypeScript engine only after one release of parity green in CI equivalent local runs |
| AC-4 Durable state | Restart survival suite per entity, revision conflict cases, degraded save queue case | Manual two tab conflict check in browser |
| AC-5 Agent plane | Orchestrator tool loop tests with mocked providers, tool safety table test (every tool read or proposal, none submit), confirm idempotency and token reuse tests, upload confinement tests | One live chat turn per provider with mocked keys absent expected to fail closed, not hang |
| AC-6 Frontend shape | Facade behaviour tests (same responses through old and new client paths), shared type compile via lint, store tests proving server state is not duplicated in zustand beyond caches | Page checklist for touched pages |
| AC-7 Live updates | Relay unit tests with a fake upstream (refcount open and close, slow client drop), hook tests | Live ticks visible on Dashboard during market hours; after hours stale markers asserted |
| AC-8 Test wiring | The scripts themselves are the test: `test:backend`, `test:frontend`, full runs recorded in PR evidence | Baseline counts recorded at P0 (backend suites on current disk) |
| AC-9 Honest surface | Snapshot style assertions: alpha responses carry no IC or IR fields, seeded runs carry demo label, connector profiles list contains no dead connectors, Pixel Office route gated | Settings page visual check |
| AC-10 Version and config | Health version equals package.json version test, env example completeness grep in review checklist | Stack script run from a clean shell with only documented env vars |

Spec 0006 AC traceability lives in its implementation plan self-review. This file does not replace it; it extends the same rule to the full app.

## Phase gates

- **P0 Rebaseline exit gate:** stack restarted on current disk, parallel work reviewed and committed in slices, `test:backend` green on the full backend folder, `test:frontend` runner declared and the frontend suite either green or with failures triaged into named quarantine issues (no silent skipping), spec 0006 plan reissued against `intradayAnalytics.ts` and the hybrid screener.
- **P1 exit gate:** bridge versus core parity suite green, fallback flag exercised once in tests, latency note recorded.
- **P2 exit gate:** parity fixtures green for backtest, correlation, breadth. TypeScript engine deletion is a separate commit after one green release window.
- **P3 exit gate:** restart survival suite green per entity, conflict cases green, SSE reconnect case green.
- **P4 exit gate:** confirm path tests green for chat and intraday proposals (success, refusal, reuse, expiry), upload confinement and SQL guardrail cases green.
- **P5 exit gate:** relay refcount tests green, fallback polling test green with relay down.
- **P6 exit gate:** facade tests green, honest surface assertions green, full battery (backend, frontend, lint, targeted Python) green, live smoke checklist signed per touched page.

## What automated tests will not prove (named honestly)

- Real broker order placement. Tests use paper mode and mocks. Live submission stays gated by core session mode, live enable switch, and broker bracket capability, and is verified by refusal handling plus a manual paper session check, never by a live money test.
- Market hours only behaviour. Pre open forming range, the dropped 09:15 bar, and weekend stamps are fixture driven. Live session behaviour is smoke checked during market hours when available.
- LLM free text quality. Provider streaming and tool parsing are mocked. Live provider smoke checks shape and failure mode only.
- Visual and accessibility quality. Component tests cover states and text. Pixel level regression and a full accessibility audit remain follow up work.
- Load beyond current budgets. Batch caps and timeouts are tested. A load test harness is out of scope unless screener or relay latency data in P1 or P5 demands it.

## Baseline recorded at blueprint time

- Backend: `cd vibe-trading && ./node_modules/.bin/tsx --test backend/__tests__/*.test.ts` passed 162 of 162 on 2026-12-06 (includes the newer intraday analytics and upgrade suites landed in parallel work).
- Frontend: about 108 Vitest style files exist, but `package.json` has no test script and no vitest dependency, so they do not run via npm today. Wiring them is P0 work, not an assumption.
- Python: core suites run from repo root with `uv run pytest -c pyproject.toml <paths> -q`. Targeted interface suites for workspace persistence and bracket orders already exist and are the anchors for P3 and P4.
