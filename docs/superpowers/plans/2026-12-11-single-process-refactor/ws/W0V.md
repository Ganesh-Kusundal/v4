# W0V — Verify leads (wave 0)

## Wave/gate

- **Wave:** 0, read-only, runs beside W0 (master §0.3). Downstream of L0 only.
- **Gate to leave the wave:** each lead has a verdict (master §0.3 proof column). Wave-0 gate itself (§4) is W0's hash gate; W0V's exit condition is verdict completeness. Fixes nothing.
- **Merge order:** §4 lists no merge order for wave 0 (—). W0V feeds W1D and W1E (§4 graph: `W0V --> W1D`, `W0V --> W1E`), and per-lead owners in §0.2.
- **Live trading (corrections R6 / D7):** L0, waves 0–2b — core live strategy orders only at a tagged wave boundary after the gate and the owner's out-of-sandbox run; Node desk live orders allowed after wave 1's gate. W0V itself changes no code.

## Files

Authority: `file-manifest.csv` (computed 2026-12-11). W0V owns **0 existing manifest rows**; it writes exactly one new file.

| final_action | Count |
|---|---:|
| modify | 0 |
| move | 0 |
| delete | 0 |
| untouched | 0 |

- Grouped by directory: one new file, `docs/superpowers/plans/2026-12-11-single-process-refactor/leads.md` (the plan folder).
- **NEW_DIRS (`check_ownership.py`):** `docs/superpowers/plans/2026-12-11-single-process-refactor` is listed for W0V (`check_ownership.py:22`; corrections R2–R4: "W0V writes `leads.md` — Granted the plan folder"). Without it, `leads.md` would fall under `docs/` (W5D).
- Co-owner order: none. Read-only over every other tree: W0V edits no source, test or fixture file.

## Consumes / Produces

**Consumes**

- Every lead in master §0.2 marked `W0V`, each to be confirmed, refuted or narrowed with file and line (§0.3 rules: "A lead is confirmed with file and line before work is built on it").
- The downstream task each lead gates (§0.2 "Home in this plan" column, listed per task below).

**Produces**

- `docs/superpowers/plans/2026-12-11-single-process-refactor/leads.md` — one verdict per lead, with file and line (§0.3).
- Routing, not fixes: each confirmed lead goes to its §0.2 owner (e.g. A9 rows "go to its file's owner"; brokers leads to W1D T6–T7).

## Tasks

Conflict (one line): §0.2 sends the replay-guard lead to `W3A T3`; corrections R8 moves `test_replay_does_not_block_live_orders` to wave 3c — Part 2 wins, verdict routing unchanged.

Each task's proof is the verdict in `leads.md`; no source names a unit test for the verdict itself, so each task states "no named test — gate: wave 0 (each lead has a verdict)" explicitly, per brief rules. Downstream named tests are noted where a source gives one; they belong to the downstream owner, not to W0V.

1. **A1 — `mark_filled` on real fills** (§0.2: lead, W0V, then W3B). Files read: fill/bar-freeze path (exact files are the verdict's job to cite). Test: no named test — gate: wave 0 (verdict in `leads.md`).
2. **A7 — `RiskManager.check_order` test-only** (§0.2: lead, W0V, then W2D T4). Downstream task deletes it if test-only (master §0.3 W2D T4, proof "—"). Test: no named test — gate: wave 0 (verdict).
3. **A9 — `DIVERGENCE.md` rows** (§0.2: lead, W0V; each confirmed row goes to its file's owner). Test: no named test — gate: wave 0 (verdict per row).
4. **Brokers §3.2 leads** (§0.2: plausible; W0V, then W1D T6–T7): shared circuit breaker; depth ignores disconnect; no Dhan unsubscribe frame. Downstream proofs if confirmed: `test_history_failures_do_not_open_order_breaker` (W1D T6, §0.3), contract-suite cases (W1D T7, §0.3). Test (W0V): no named test — gate: wave 0 (verdict per sub-lead).
5. **Runtime and gateway leads** (§0.2: 0009 §3.3, unverified; W0V, then W3B). The master §0.2 row does not enumerate these further; the verdict cites file and line for each. Test: no named test — gate: wave 0 (verdict).
6. **Replay disables cancel/modify process-wide** (§0.2: unverified; W0V, then W3A T3). Downstream test named in sources: `test_replay_does_not_block_live_orders` — placed in wave 3c by corrections R8 (was 3b). Test (W0V): no named test — gate: wave 0 (verdict).
7. **Simulate aligns by position; equity one bar late** (§0.2: unverified; W0V, then W4A T6; deleted with T29 if confirmed). Test: no named test — gate: wave 0 (verdict).
8. **CNC sizing uses the intraday schedule** (§0.2: unverified; W0V, then W4B T1). Test: no named test — gate: wave 0 (verdict).
9. **Issue 6 — circuit-prone mapping** (design §1 issue 6 / master W1C T6): corrections R9 requires W0V to confirm or refute it first; if it is not a defect it is dropped and the wave-1 gate does not count it. Note D11 (Task-level conflict): fixes for T6 in Node are dropped and done once in the Python port (W4B) — the verdict still decides whether the wave-1 gate counts it. Test: no named test — gate: wave 0 (verdict); wave-1 gate per R9.

## Shims

None. W0V is read-only and fixes nothing; it moves or renames no module, so the corrections shim rule (R2–R4) imposes nothing. Downstream owners who act on a verdict and move a module must leave/list shims in their own hand-offs.

## Review disposition

| Finding (`review.md`) | Disposition |
|---|---|
| §A issue 6: circuit-prone mapping has no named test and "may not be a defect, so the wave-1 gate can be unmeetable" | Fixed in corrections R9: W0V confirms or refutes first; if not a defect, dropped from the gate. The Node-side fix itself is Dropped by decision D11 (done once in W4B). |
| §A issues with "lead/unverified" status feeding downstream tasks (A1, A7, A9, §3.2/§3.3 leads in §0.2) | Fixed in corrections R9/R10 pattern + master §0.3: each is a W0V verdict task above, routed to its §0.2 owner; downstream named tests exist only where sources give one (Tasks 4, 6). |
| §C.3: W0V's `leads.md` is under `docs/` (W5D); W0V owns zero manifest rows | Fixed in corrections R2–R4: plan folder granted to W0V in `NEW_DIRS` (`check_ownership.py:22`). |
| §C.6: `test_replay_does_not_block_live_orders` is in 3b (W3A T3) but the replay guard removal is in 3c | Fixed in corrections R8: test moved to the 3c gate. W0V's verdict (Task 6) is unaffected. |
| Must-fix 2 (part): "Give W0 and W0V real ownership rows (`leads.md`, …)" | Fixed in corrections R2–R4: NEW_DIRS grant for the plan folder; W0V still has 0 manifest rows by design (it creates nothing else). |
| §B (exec-strategy-analytics) "Contract conflicts", `check_order` row: confirmed test-only, callers are 4 execution test files | Evidence for Task 2's verdict, not a W0V fix: verdict recorded in `leads.md`; deletion is W2D T4 (§0.2/§0.3), and deleting it edits those 4 test files' call sites (named in the downstream report per §0.3 rules). No separate disposition needed from W0V. |

No §D ordering risk is assigned to W0V: D.9's lesser wave-1 items are W1A/W1D/W3A matters. If a verdict confirms a §D.9 item (e.g. removing `NullStreamBackend` raising at `live.py:603`), it is routed to that item's owner in `leads.md`.

## Handoff checklist (master §2, copied)

```bash
python docs/superpowers/plans/2026-12-11-single-process-refactor/check_ownership.py W0V <base-commit>
.venv/bin/lint-imports
.venv/bin/python scripts/ruff_ratchet.py && .venv/bin/python scripts/mypy_ratchet.py
.venv/bin/python -m pytest <owned test paths> tests/golden -q -m "not live"
```

For W0V: owned test paths = none (read-only; its gate is verdict completeness in `leads.md`, not a test run — `tests/golden` in the template line is W0's suite, run by W0/the integrator). Master §2 isolation prerequisite (own worktree, `uv sync --frozen`, path assert) still applies before any test run.
