# W5D — Docs (wave 5)

Consolidated from: master plan §0.2 (A8), §4, §5 (W5D); `corrections.md` Part 1 (D2) and Part 2 (R2–R4, R5, D9, D10); `review.md` A–D; `verify/tests.md`, `verify/brokers.md`, `verify/node-backend.md`, `verify/domain-support.md`; `file-manifest.csv`. Later source wins.

## 1. Goal and wave

Rewrite the living documentation to describe the tree as it is after wave 4c, and check every path that `CLAUDE.md` names against the tree. Historical documents stay as records.

- **Wave:** 5. **Depends on:** W4F (4c tag); written against what W5B and W5A merge.
- **Merge order in wave 5:** W5B, W5A, **W5D** (last).
- **Live trading:** not affected; no code changes.

## 2. Files

255 manifest rows, all modify, W5D the only owner.

| Directory | Rows |
|---|---|
| repo root (`CLAUDE.md`, `README.md`) | 2 |
| `docs/` root (incl. `README.md`, `ARCHITECTURE.md`) | 3 |
| `docs/superpowers/plans/` | 94 (54 of them are this plan: the master plan and its folder) |
| `docs/superpowers/specs/`, `briefs/` | 28, 1 |
| `docs/architecture-review/` | 36, plus 9 scripts in `2026-12-11-platform-review-scripts/` |
| `docs/specs/` and its four sub-folders | 9 + 2 + 2 + 3 + 4 |
| `docs/audits/2026-09/`, `docs/audit/`, `docs/archive/2026-08/`, `2026-09/` | 10, 7, 3, 6 |
| `docs/design/`, `docs/diagrams/`, `docs/investigation/` | 9, 6, 2 |
| `docs/operations/` and `runbooks/`, `docs/runbooks/` | 1 + 8, 2 |
| `docs/adr/`, `docs/api/` | 5, 3 |

No delete, no move, no manifest note. New directories: none. Not owned: `.claude/CLAUDE.md` (untouched), `vibe-trading/README.md` (W4F), `gateway/README.md` (deleted by W4F), `services/duckdb-analytics/README.md` (W4D).

## 3. Consumes / Produces

**Consumes**
- The tree at the 4c tag plus the wave-5 merges of W5B and W5A.
- The list of deleted surfaces from W4F; the operator commands `GET /safety`, `POST /safety/kill-switch`, `POST /safety/live-orders` (W1E T10); `leads.md` verdicts from W0V.
- Decisions that the docs must state correctly: tests stay under `trading/tests/` (D9); core auth and `httputil` remain, unconfigured (D10); `deploy/` got minimal edits only (D2).

**Produces**
- `CLAUDE.md`, `README.md`, `docs/ARCHITECTURE.md` and the operations docs describing one process, with every path in `CLAUDE.md` checked.
- Diagrams that match the new structure.

## 4. Tasks

1. **Rewrite the living docs to the new structure.** `CLAUDE.md`, `README.md`, `docs/README.md`, `docs/ARCHITECTURE.md`, `docs/api/`, `docs/operations/` and both runbook folders: one process, `build_pipeline`, the feed in `market_data`, the desk and agent in Python, no Node backend, no gateway service, the `/safety` commands. Test: none named in the sources; proof is task 2. [plan W5D]
2. **Check every path in `CLAUDE.md`.** Each module path, function name and command named in `CLAUDE.md` is confirmed with `git grep` against the tree, and each command is run or marked unverified. Test: none named; the check output goes in the hand-off. [plan W5D; `CLAUDE.md` standing lesson 2]
3. **Stale diagrams.** Redraw or retire the diagrams in `docs/diagrams/` that show the old wiring. Test: none. [plan §0.2 A8; 0009 A8]
4. **Mentions of removed things.** Remove or correct, in living docs only, mentions of the Node backend, the gateway service, `tradex_gateway`, and tests deleted with their modules. The 547 mentions of `trading/tests` in 61 files stay valid because tests do not move (D9); fix only those that name a deleted test. Test: none; proof is a `git grep` list of what remains, each marked historical. [`verify/tests.md`; D9]
5. **Broker mixin text.** If W1D or W5B deleted the docstring-only `brokers/.../common/mixins/orders.py` and `marketdata.py`, place their text in the broker docs. Test: none. [`verify/brokers.md`]

## 5. Shims and hand-off notes

- No code, no shims.
- No test of another owner should break. If a test reads a doc file (for example a guard that checks doc paths), report it; do not edit the test.
- The plan folder (`docs/superpowers/plans/2026-12-11-single-process-refactor/**`, the briefs in `ws/`, `leads.md`, `manifest.py`, `check_ownership.py`) is in W5D's rows but is a working record of this refactor. Do not rewrite it; see open question 1.
- Report every path in a living doc that could not be confirmed.

## 6. Findings in this area

| Finding | Disposition |
|---|---|
| Review B tests: 547 mentions of `trading/tests` in 61 doc files, to change with the W5C move | dropped: D9 removed the move; the remainder is task 4 |
| Review B tests / domain-support E25: golden generator scripts name old paths and have no owner | OPEN (question 2) |
| Review B brokers: docstring-only mixins, "text to docs, W5D" | task 5 — **no-op 2026-12-12**: neither file was deleted, so the condition did not happen (`mixins/orders.py` and `mixins/marketdata.py` still hold the REF-8 record) |
| Review C1: wave labels disagree between plan §5 headings, §0.4 and the manifest | INT (plan upkeep before wave 0); not rewritten in wave 5 |
| Review C9: stale numbers in plan §3 | INT (plan upkeep); not rewritten in wave 5 |
| Review C10: plan §5 "Files" lines contradict the manifest | INT (plan upkeep); the briefs carry the manifest's view |
| Review C11: "nothing under `deploy/` changes" vs D2 | task 1 states D2 as decided |
| Review D1: kill switch had no reset or arm command | fixed by R5 in wave 1; task 1 documents the commands |
| Review C3: `leads.md` is under `docs/` (W5D) but written by W0V | fixed: W0V is granted the plan folder (R2–R4) |
| `verify/node-backend.md`: `pyproject.toml:81` calls `vibe-trading` a third-party clone | INT at merge; task 1 describes it as the product UI |
| `verify/node-backend.md`: `deploy/compose.yml` describes services that no longer exist | W4F open question 2; task 1 says what is decided there |
| Manifest: `docs/architecture-review/2026-12-11-platform-review-scripts/` holds 9 script files under `docs/` | left as historical record (open question 1) |

## 7. Out of scope / moved elsewhere

- W5C and its doc updates: dropped by D9.
- Code comments in source trees: W5B task 5 and the file owners.
- `DIVERGENCE.md` rows (0009 A9): each confirmed row goes to its file's owner after W0V.
- READMEs inside `vibe-trading/`, `gateway/`, `services/`: W4F and W4D.
- Rewriting specs 0008 and 0009, audits, archives and past plans.

## 8. Gate to hand off

- Every path in `CLAUDE.md` confirmed against the tree, with the check output attached.
- `check_ownership.py W5D <base>` passes; no file outside `docs/`, `README.md`, `CLAUDE.md` changed.
- The integrator's full-suite run for wave 5 stays green.
- Hand-off lists the docs left as historical, the unconfirmed paths, and the open questions.

## 9. Open questions

1. **Which docs are living.** The manifest marks all 255 rows `modify`. Plan §5 says "rewrite to the new structure" without saying which of the audits, archives, specs, past plans and this plan's own folder are records to leave alone. Task 1 lists the living set it assumes; confirm or extend it.
   **Ruled 2026-12-12: the living set is `CLAUDE.md`, `README.md`,
   `docs/README.md`, `docs/ARCHITECTURE.md`, `docs/api/`, `docs/operations/` and
   both runbook folders.** Everything under `docs/audits/`, `docs/archive/`,
   `docs/design/`, `docs/specs/`, `docs/superpowers/` and this plan folder is a
   record: history is not rewritten to look tidy. Cost if wrong: a stale
   sentence survives in a document nobody is expected to act on.
2. **Golden generator scripts.** `scripts/generate_goldens*.mjs`, `scripts/regenerate-goldens.sh` and `openalgo-charts.pin` are untouched rows with no owner, and `CLAUDE.md` documents them. If their paths change, who edits the scripts? W5D can only document the result.
