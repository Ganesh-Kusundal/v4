# W4F — Deletions (wave 4c)

Consolidated brief. Sources: master plan §4/§5 (W4F), §2 (handoff), `corrections.md` Part 1
(dead-code list, INT/D2 row) and Part 2 (R2–R4 shim rule, R6 compat router, D2, D9, D10),
`review.md` §B/§C/§D/§F, `verify/node-backend.md`, `verify/routes-node.md`, `verify/data-gateway.md`
(deploy parts), `verify/frontend.md`, `verify/tests.md`, `file-manifest.csv`. Part 2 wins.

**D10 boundary (load-bearing):** core auth (`interfaces/src/tradex_interfaces/auth/**`, untouched)
and `httputil/**` (`tradex_http`, untouched) are **not** deleted by W4F and are never listed as
deletions here. Only the **gateway shell** (incl. gateway auth) and the **Node backend** are deleted.
W4A does not strip auth dependencies (D10); the loopback assert in every mode is an INT wave-0 task.

## Wave / gate / merge order / live trading

| Item | Value |
|---|---|
| Wave | 4c (sole workstream; INT does the deploy/script edits at the same merge, D2) |
| Gate to leave the wave (§4) | Suite green with the Node backend and gateway shell removed; core auth retained untouched per D10; loopback assert holds in every mode |
| Merge order | After 4b (W4E). Deletes only what W4E no longer reads; 4a gate already proved Python outputs equal the fixtures |
| Live trading (R6/D7) | Before 4c gate: no live strategy orders in core during 3a–3b, Node desk paper-only 3a→4c. **After the 4c gate passes: yes** (desk is Python now) |

## Files (manifest counts by action, grouped by dir; co-owners)

278 rows list W4F, but most are upstream-owned rows where W4F is the *last* owner — the table
separates what W4F actually edits/deletes from rows it inherits.

**W4F acts (final action in W4F's wave):**

| Dir | delete | modify | Co-owners / notes |
|---|---|---|---|
| `vibe-trading/backend/**` | 110 (39 sources + 71 `__tests__`) | 0 | W1C (wave 1 interim fixes, then W4F deletes) |
| `vibe-trading/server.ts` | 1 | 0 | W4F sole — includes Express static/SPA serving replaced by T1 |
| `gateway/src/tradex_gateway/**` (shell left after W3B moves) | 20 (`__init__`, `__main__`, `app.py`, `auth.py`, `cli.py`, `models.py`, `routes/*` ×14) | 0 | `app.py` co-owned W3B (3a extraction, §data-gateway) |
| `gateway/` root + tests | 3 (`README.md`, `pyproject.toml`, `tests/test_auth.py`) | 0 | gateway shell auth test only |
| `vibe-trading/` top-level | 0 | 11 (`package.json`, `package-lock.json`, `tsconfig.json`, `vite.config.ts`, `vitest.config.ts`, `index.html`, `metadata.json`, `.env.example`, `.gitignore`, `README.md`, `postcss.config.js`, `tailwind.config.ts`, `LICENSE`) | W4F sole; exact keys in T2 |
| `interfaces/src/tradex_interfaces/fastapi_app.py`, `routes/stream.py` | 0 | 2 | INT/W3D/W4F and W3D/W4F — static mount + SPA fallback registration (T1); W4F edits only at INT's direction |
| `observability/tests/test_deploy_artifacts.py` | 0 | 1 | W4F (4c) then W5A (wave 5) |

**Inherited rows — W4F does not edit these** (listed so the counts reconcile):
`gateway/tests/**` 43 `move` (W3B, wave 3a, to `market_data/tests/feed/` — only the 1 delete above is
W4F's); `trading/tests/interface/**` 85 `modify` (W1E/W4A — under D10 the auth-importing interface
tests **stay**; W4F deletes no core-auth test. OPEN 1 on why W4F is still a listed owner).

**Explicitly not W4F's:** `interfaces/.../auth/**` 8 rows `untouched`; `httputil/**` 4 rows
`untouched` (real `def keys_match` is in `httputil/src/tradex_http/keys.py`; core auth keeps
importing it per D10). `deploy/Dockerfile`, `deploy/Dockerfile.vibe`, `scripts/{predeploy_gate,coverage_floors,dev_stack}.sh`
are INT's rows (modify), done at the 4c merge per D2 — W4F lists them, INT edits them.
`deploy/compose.yml` remains `untouched` and still describes the Node/gateway services (OPEN 2).

## Consumes / Produces

**Consumes:** W4E UI running on the generated client (nothing reads Node); W4B/W4C/W4D Python
ports proven at the 4a gate; W3B's moved gateway services in `market_data` and the `/v1/*`
compatibility router (R6); INT loopback assert (wave 0, every mode).

**Produces:** one Python process serving the built UI; Node backend, `server.ts` and gateway shell
gone; compat router gone; `tradex_gateway` removed from packaging/contracts/CI/coverage by INT.

## Tasks

- [ ] **T1** The Python app serves the built UI: static mount for `dist/` (vite `closeBundle` copies
  to `dist/frontend/assets` — core must serve that path) **plus SPA fallback** for client routes
  (`/runs/:id`, `/options`, `/correlation`, `/settings`, `/alpha-zoo`), which `server.ts:50-53` does
  today and no Python code does. *Test: no named test — gate: built UI loads and client-routes resolve
  against the core alone (recorded-stream evidence from W4E T2); `test_removed_surfaces` (T3) passes.*
- [ ] **T2** Delete the Node backend (`vibe-trading/backend/**`, 110 files incl. 71 tests — the only
  executable spec of desk behaviour, deleted only after the 4a gate proved the ports) and the gateway
  service shell (20 `gateway/src` files + `README.md`/`pyproject.toml`/`test_auth.py`, incl. gateway
  auth `auth.py`). Delete the `/v1/*` compatibility router mounted by W3B T10 (R6: deleted in 4c).
  Top-level edits per `verify/node-backend.md`: `package.json` (`dev`→`vite`, drop `start` and
  `test:backend`, drop express/multer/dotenv/ws/@google/genai deps), `tsconfig.json` (drop `backend`
  and `server.ts` from `include`, add `shared`), `vite.config.ts` (**add `server.proxy` to core with
  `ws: true` for `/ws/stream`** — none exists today; this is the dev-loop fix), `metadata.json`
  (drop server-side-Gemini capability), `.gitignore` (drop `.data/`, `.uploads/`).
  *Test: no named test — gate: §4 4c gate (suite green; `grep -rn tradex_gateway` over src/pyproject/CI
  returns only historical docs).*
- [ ] **T3** Extend `tests/test_removed_surfaces.py` (INT-owned guard, extended at INT's hand) to hold
  the deletions: Node backend, `server.ts`, gateway shell/package. *Test: `test_removed_surfaces`
  itself (master §5 T3) — gate: it fails if any deleted surface reappears.*
- [ ] **T4 (INT, at the 4c merge — D2)** Minimal edits only: `deploy/Dockerfile:61-62` (stop copying
  `gateway/`; keep `httputil/` — D10), `scripts/predeploy_gate.sh` (drop `tradex_gateway`),
  `scripts/coverage_floors.py` (drop the gateway coverage row), `scripts/dev_stack.sh` (stop launching
  `python -m tradex_gateway serve` / the Node dev server), `observability/tests/test_deploy_artifacts.py`
  (stop asserting the gateway service exists; `:1816,:1851` import `tradex_gateway.cli`).
  INT also removes `tradex_gateway` from `pyproject.toml`, the import contracts and CI
  (`.github/workflows/quality-gate.yml` `test:backend`). *Test: `test_deploy_artifacts` (edited) +
  `lint-imports` 0 violations.*
- [ ] **T5** Cut-over hygiene: enter 4c with **no pending order proposals** (in-flight proposals in
  `backend/.data/order-proposals.json` are lost unless expired first — `verify/node-backend.md`
  "Node-side state"); remove the untracked `.data/` artefact by hand (not in git); confirm the ~12
  gateway HTTP-shell tests were deleted/rewritten by W3B/W4A (they are not moved — §data-gateway),
  and that no test of a deleted module remains (D9: deleted by the deleting workstream via the
  integrator). Core-auth tests stay (D10). *Test: no named test — gate: full suite green at the 4c tag.*

## Shims

Shim rule (Part 2): INT deletes the last compatibility shims **at the latest at the 4c merge** —
that includes any re-exports W3B/W3A left at moved paths still imported from code W4F deletes, and
the `/v1/*` compat router (deleted in T2, not shimmed). W4F lists every shim it removes or finds in
its hand-off; it leaves no new shim (the deleted surfaces have no Python successor path to alias to).

## Review disposition

| Item (review.md) | Disposition |
|---|---|
| §B data-gateway: gateway routes/tests, `deps.py` executor, `_Metrics`, `/v1/brokers` + per-capability health | Fixed upstream: services moved by W3B (3a), core routes by W3B T10 + W4A T7; T2 deletes the shell only after those land. Executor/health semantics carried by W3B, not re-decided here |
| §B data-gateway: `observability/tests/test_deploy_artifacts.py` asserts gateway service; deploy untouched | Fixed D2: T4 INT minimal edits at 4c. `deploy/compose.yml` still stale — OPEN 2 |
| §B tests: 34 tests exercise deleted modules; gateway shell tests moved not deleted | Fixed: T5 + D9 (deleted/rewritten by owner via integrator); the manifest's `move` rows for shell tests are superseded — OPEN 1 covers the residue |
| §B interfaces E1: 16 auth-only tests; manifest action wrong | Fixed by D10: core auth untouched, so the 16 tests stay and are **not** deleted. Part 1's "W4F deletes the 11 auth-only tests" is overridden (and the count was 16, review §C8) |
| §C2 dead manifest rules (`test_deploy_artifacts` W4F/W5A row) | Fixed: row now reads W4F→W5A modify, waves 4c 5 (T4) |
| §C11 "nothing under `deploy/` changes" vs D2 | Fixed D2: minimal INT edits only (T4); compose.yml exception is OPEN 2 |
| §D2 waves 3a→4c desk loses its data source; nobody owns `vibe-trading/backend/` | Fixed R6: W3B T10 compat router serves `/v1/*` from core; Node gateway base URL repointed by INT (one setting) in 3a; router deleted here in T2 |
| §F auth deletion (strip 9 files, delete 16 tests) | Dropped per D10 for core auth + `httputil`; gateway auth goes with the shell (T2) |
| §F envelope versioning | Dropped (Part 2 scope table) — no dual-serve shim left at 4c |

**OPEN 1** — Manifest still lists W4F as an owner on 85 `trading/tests/interface/**` rows
(`modify`). Under D10 W4F edits none of them. Needed: INT drops W4F from those rows (or confirms a
4c edit exists) before the ownership check means anything at 4c. **OPEN 2** — `deploy/compose.yml:145-154`
still defines the Node + gateway services and is `untouched`; D2's INT list does not name it.
Needed: owner decision — add compose.yml to T4's minimal edits or record it as a known stale file.

## Handoff checklist (master §2)

- [ ] Own environment: worktree + `uv sync --frozen`; `tradex_domain.__file__` path assert passes.
- [ ] `check_ownership.py W4F <base-commit>` clean (resolving OPEN 1); `lint-imports` 0 violations,
  `ignore_imports` empty after `tradex_gateway` removal (INT).
- [ ] `scripts/ruff_ratchet.py` / `scripts/mypy_ratchet.py` not raised (mypy_ratchet's gateway paths
  are W5B's wave-5 fix — list any interim break in the hand-off, do not edit W5B's file).
- [ ] Full owned test paths + `tests/golden` (`-m "not live"`); integrator runs the whole suite and
  golden-day hashes; one owner run of `trading/tests` outside the sandbox.
- [ ] Fresh reviewer reads the diff against this brief before merge.
- [ ] Hand-off lists: every test broken but not owned (D9 route via integrator), every shim removed,
  the INT T4 edits confirmed, and OPEN 1–2. No `interfaces/.../auth/**` or `httputil/**` file touched.
