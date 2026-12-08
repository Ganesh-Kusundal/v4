# Spec 0007 P3 exit evidence (2026‑12‑08)

Scope: dirty tree = P3 commits `b8e409e9..8cf1332a` plus this Task 6 diff, on
`feat/intraday-edge-rebuild`. Counts below were re-run at this boundary; they
supersede any earlier numbers. No service was started/restarted, no broker
contacted, no order sent.

## What shipped

| Task | Commit | Surface |
|---|---|---|
| 0 | `b8e409e9` | Dedicated intraday workspace suite (conflict adoption, offline fallback, disk rehydration) |
| 1 | `05ac6b92` | Core `agent_entities` CAS store + `/api/agent/entities/{kind}/{id}` routes |
| 2 | `315ac2b2`, `7371d0de`, `5b696c8e` | BFF session/goal cache-over-core; `X-API-Key` header alignment + compose token wiring; bounded queue + SSE replay + degraded health |
| 3 | `9017d9ba` | Settings families (LLM, provider keys masked, custom providers, data sources, channels) |
| 4 | `9bf47699` | Research artifacts, lab jobs, scheduled runs |
| 5 | `8cf1332a` | Swarm runs persist; `retry?resume=true` resumes stored stage state |
| 6 | this commit | Lost-response idempotency + two-writer conflict tests; this evidence |

## Verification battery (2026‑12‑08, local Python 3.13 / Node 22)

| Check | Result |
|---|---|
| Backend TS (`tsx --test backend/__tests__/*.test.ts`) | **296 passed** |
| Frontend vitest (`npm run test:frontend`) | **1059 passed** (111 files) |
| Python P3 suites (agent store/routes, workspace persistence, restrictions) | **84 passed** |
| `lint-imports` | 16 kept, 0 broken |
| `tsc --noEmit` | Pass |
| `git diff --check` | Pass |

Python 3.12 parity was not run locally (local interpreter is 3.13); CI owns
that evidence. The full Python suite was not rerun for P3 — changes are
confined to the agent store/routes plus TypeScript.

## Semantics worth knowing

- **Queue:** one bounded FIFO (256) across entity kinds in `entityPersistence.ts`.
  Same-entity writes coalesce to the latest payload; CAS revision is checked
  at execution, so a retried write after a lost response conflicts instead of
  double-applying (pinned by test). Overflow drops the oldest queued op and
  increments `dropped`; transport failure keeps the op at the head, sets
  degraded, and retries every 1s. The queue is in-memory: a BFF restart
  during a core outage loses queued-but-unflushed mutations (the cache served
  them meanwhile). `/api/health` exposes `persistence.degraded/pending/dropped`.
- **SSE replay:** session broadcasts are logged per session (cap 200),
  persisted inside the session entity at mutation boundaries, and replayed on
  reconnect via `Last-Event-ID`; `stream_reset` signals a too-old cursor.
  Global event sequence survives restart via the persisted high-water mark.
- **Auth:** the BFF now sends the core token as `X-API-Key` (what core
  `require_auth` accepts); the compose vibe service takes `CORE_SERVICE_TOKEN`
  from the same `TRADEX_API_KEY` secret the api service requires.
- **Size ceiling:** whole-session documents ride the 4 MiB core body limit;
  a transcript beyond that fails writes (degraded) rather than truncating.

## Still operator-gated (not P3 code)

- Browser two-tab conflict check and golden paths on a booted paper stack.
- Clean-clone compose boot (needs operator secrets by name).
- Crash drill on the booted stack; Python 3.12 CI/container parity run.
