# W5D — Docs (wave 5)

Consolidated brief. Sources: master plan §4/§5 (W5D), §0.2 (A8 `DIVERGENCE.md` rows, W0V),
§2 (handoff), `corrections.md` Part 1 (dead-code list mentions `CLAUDE.md`), Part 2 (R2–R4:
`leads.md` granted to W0V, plan folder excluded from W5D's rewrite scope in practice),
`review.md` §B/§C, `verify/tests.md` (docs half), `file-manifest.csv`. Part 2 wins.

## Wave / gate / merge order / live trading

| Item | Value |
|---|---|
| Wave | 5 (last merge of the wave) |
| Gate to leave the wave (§4) | Shared wave-5 gate; W5D's own gate is T1's path check below |
| Merge order | W5B, W5A, **W5D** (§4) — docs are written against the final post-4c structure |
| Live trading (R6/D7) | After the 4c gate: **yes, at a tag**. Docs-only change; no trading impact |

## Files (manifest counts by action, grouped by dir; co-owners)

221 rows, all `modify`, W5D sole owner (waves column: `5` on every row).

| Dir | modify |
|---|---|
| `docs/superpowers/**` (plans/specs/briefs) | 89 |
| `docs/architecture-review/**` | 45 |
| `docs/specs/**` | 20 |
| `docs/audits/**` + `docs/audit/**` + `docs/archive/**` | 10 + 7 + 9 |
| `docs/design/**`, `docs/operations/**` (+runbooks), `docs/diagrams/**` | 9 + 9 + 6 |
| `docs/adr/**`, `docs/api/**`, `docs/runbooks/**`, `docs/investigation/**`, `docs/` root (3) | 5 + 3 + 2 + 2 + 3 |
| `README.md`, `CLAUDE.md` | 1 + 1 |

Ownership ≠ rewrite scope: most of `docs/**` is historical record (past audits, specs, the design
HTML). W5D rewrites the *living* docs (T1–T3) and leaves history as history (OPEN 1).

## Consumes / Produces

**Consumes:** the final structure after waves 0–4c (single process, `build_pipeline`, desk/agent in
Python, tests under `trading/tests/` per D9); W0V's `leads.md` verdicts (§0.2 A8/A9 rows routed to
file owners — W5D records the outcome, does not re-verify leads).

**Produces:** `README.md` / `CLAUDE.md` / `ARCHITECTURE.md` describing the new structure, with every
path in `CLAUDE.md` verified against the tree; runbooks for the new kill-switch/arm commands (R5,
W1E T10 routes) replacing restart-only recovery.

## Tasks

- [ ] **T1** Rewrite `CLAUDE.md`, `README.md`, `docs/ARCHITECTURE.md` to the new structure; every
  path named in `CLAUDE.md` checked with `git grep` and resolved against the tree (master §5 W5D).
  *Test: no named test — gate: a script/`git grep` pass over `CLAUDE.md` finds no path that does not
  exist in the post-4c tree.*
- [ ] **T2** Update stale diagrams and the `DIVERGENCE.md` rows W0V confirmed (master §0.2: A8
  "dead context fields, stale diagrams" → W2C T6, W5D; A9 rows each confirmed row goes to its file's
  owner — W5D records, owners fix). Retire references to deleted surfaces: Node backend, gateway
  shell, `tradex_trading` package, moved feed modules. *Test: no named test — gate: `git grep` over
  `docs/` for `tradex_gateway` / `vibe-trading/backend` returns only historical docs (audits/specs
  dated before wave 5), listed in the hand-off.*
- [ ] **T3** Document the operator surface that is new by wave 5: kill-switch trip/reset and
  live arm/disarm (`POST /safety/*`, R5), one-process boot, `tradex sync` as the only repair path,
  loopback-only/no-auth posture (D10: core auth code remains but unconfigured; `httputil` stays).
  *Test: no named test — gate: each documented command exists in the tree (`git grep` for the route/
  CLI name).*
- [ ] **T4** Leave test-layout docs honest under D9: tests stay under `trading/tests/` (W5C dropped),
  so the 547 `trading/tests` mentions in 61 doc files (`verify/tests.md`) mostly remain true — fix
  only mentions of tests deleted with their modules (gateway-shell and Node-backend tests, 4c).
  *Test: no named test — gate: `git grep -rn "trading/tests" docs CLAUDE.md README.md` sampled; no
  mention points at a deleted test file.*

## Shims

None (docs workstream; no module moves).

## Review disposition

| Item (review.md) | Disposition |
|---|---|
| §B tests: 547 `trading/tests` mentions in docs (W5D, "same wave as W5C") | Fixed by D9: W5C dropped, tests stay — T4 narrows this to deleted-test mentions only. The mass rewrite the review implies is not needed |
| §B tests: golden-generator scripts and `openalgo-charts.pin` name old paths (unowned) | OPEN 2: scripts are `untouched`/unowned in the manifest, docs are W5D's — the scripts themselves need an owner (INT) before W5D can document them truthfully |
| §C9 stale numbers in plan §3 | Fixed upstream (manifest regenerated; plan §3 corrected). W5D does not rewrite plan history — see OPEN 1 |
| §A8 stale diagrams (via §0.2) | Fixed: T2 |

**OPEN 1** — Rewrite scope inside the 221 owned rows: which `docs/**` files are living docs (rewrite)
vs historical record (leave)? Needed: INT/W5D list before wave 5; the plan folder
(`docs/superpowers/plans/2026-12-11-single-process-refactor/**`, incl. `ws/*.md` briefs and
`leads.md`) should be excluded — W0V was granted the plan folder in Part 2, and briefs must not be
rewritten under the agents executing them. **OPEN 2** — Golden-generator scripts
(`scripts/generate_goldens*.mjs`, `regenerate-goldens.sh`, `trading/tests/analytics/goldens/` readers)
have no owner in the manifest; W5D can only document their fate once INT assigns one.

## Handoff checklist (master §2)

- [ ] Own environment: worktree + `uv sync --frozen` (docs-only, but the protocol is uniform; the
  path assert still applies to any test run).
- [ ] `check_ownership.py W5D <base-commit>` clean.
- [ ] T1 path check executed; `git grep` evidence (T2/T4) recorded in the hand-off.
- [ ] No code test suite is owned, but the integrator's full-suite run at the wave gate must stay
  green (docs edits must not touch code).
- [ ] Fresh reviewer reads the diff against this brief before merge.
- [ ] Hand-off lists: historical docs intentionally left stale (OPEN 1), unowned scripts (OPEN 2),
  and any path in living docs that could not be verified. No file outside W5D ownership edited —
  in particular not the plan folder's briefs.
