# Execution plan — multi-agent team (subagent-driven, per wave)

How the refactor is actually run. The master plan decides **what** (waves, tasks,
gates); the briefs in `ws/<WS>.md` decide **each workstream's work**; this file
decides **who runs what, in parallel, in what order, and how results are reviewed
and merged**. Ledger: `.superpowers/sdd/progress.md` (gitignored scratch).

## 1. Team topology

| Role | Who | Owns |
|---|---|---|
| INT (integrator) | Lead session | Dispatch, merges (serial), wiring files, manifest, wave tags, ledger, all rulings in `brief-check.md` |
| Implementer | Fresh subagent per task (`WS/Tn`) | One brief's tasks, in its own worktree, red→green→commit per task |
| Reviewer | Fresh subagent, never the implementer | Spec vs brief + quality verdict per task; re-review after fixes |
| W0V verifier | Read-only subagent(s), wave 0 + spot gates | Golden-hash checks; never edits code |

Skills: `subagent-driven-development` (overall loop), `test-driven-development`
(inside every implementer), `requesting-code-review` (reviewer template),
`verification-before-completion` (wave gates), `finishing-a-development-branch`
(wave close/tag), `dispatching-parallel-agents` (batch launches).

## 2. Isolation — mandatory per implementer (editable-venv trap)

```bash
git worktree add ../wt-<WS> -b refactor/<WS> <base-ref>
cd ../wt-<WS> && uv sync --frozen
.venv/bin/python -c "import tradex_domain, pathlib; p = pathlib.Path(tradex_domain.__file__).resolve(); assert str(pathlib.Path.cwd()) in str(p), p"
```

Last line must pass before any test run; if it fails, the agent stops and
reports BLOCKED. Branch names: `refactor/<WS>`; base ref = current
`refactor-wave-<n-1>` tag (or `refactor-base` for wave 0/1). One worktree per
workstream per wave, reused across that workstream's tasks in the wave.

## 3. Dispatch unit and per-task loop

Unit = one numbered task from a brief (`W1A/T3` etc.). INT dispatches
implementers **one task at a time** (a workstream's tasks run sequentially
inside its worktree); different workstreams run in parallel per §4.

1. INT writes the dispatch: brief path (`ws/<WS>.md`, the task's section),
   base ref, worktree, owned dirs, report path
   `.superpowers/sdd/<WS>-<Tn>-report.md`, and the exact named test(s).
2. Implementer: write failing test → see it fail → implement → see it pass →
   commit. No editing files outside ownership (`check_ownership.py`).
3. Implementer writes the full report to the report path and returns only:
   status (`DONE` / `DONE_WITH_CONCERNS` / `NEEDS_CONTEXT` / `BLOCKED`),
   commits, one-line test summary, concerns.
4. INT generates the review package: `git log --oneline <base>..<head>`,
   `git diff --stat`, `git diff -U10` → one file. Never `HEAD~1` as base.
5. Fresh reviewer subagent reads: brief section + report + review package +
   binding constraints (brief's gate, R6 live rule, shim rule). Returns two
   verdicts: spec compliance ✅/❌ and task quality approved/not.
6. Critical/Important findings → fix subagent (same worktree), implementer
   contract: re-run covering tests, append results to the report; INT
   re-dispatches the reviewer. Minor findings → ledger note for wave review.
7. Clean review → INT appends to ledger:
   `Task <WS>/<Tn>: complete (commits <base7>..<head7>, review clean)`.
8. `DONE_WITH_CONCERNS` → INT reads concerns first; correctness/scope concerns
   are resolved before review. `NEEDS_CONTEXT` → INT answers, re-dispatch.
   `BLOCKED` → INT diagnoses (context? reasoning? plan wrong?) — never
   re-dispatch unchanged.

Dispatch prompt skeleton (INT fills the brackets):

> Implement task [<WS>/Tn] from ws/<WS>.md (read its section first — it is your
> requirements, exact test names verbatim), in worktree ../wt-<WS> on branch
> refactor/<WS> from base <ref>. Owned dirs: <from brief>. Constraints:
> corrections Part 2 > Part 1 > master §5; never edit a test you don't own
> (list breakages for INT instead); leave shims per the brief. TDD: failing
> test first, commit per task. Write your full report to
> .superpowers/sdd/<WS>-<Tn>-report.md; return only status, commits, test
> summary, concerns. Do not merge, tag, or touch wiring files.

## 4. Wave dispatch schedule

Parallel batch = implementers launched together. Merges are always serial by
INT in the listed order. Base for wave *n* = previous wave tag.

| Wave | Parallel batch | Merge order (serial) | Gate evidence INT checks |
|---|---|---|---|
| 0 | W0 + W0V (read-only) | — (INT lands `tests/golden/`) | Same hash twice + after restart; baseline timings recorded |
| 0→1 | INT captures sizing/gates/fees fixtures (C11, end of wave 1) | — | Fixtures post-fix |
| 1 | W1A, W1B, W1C, W1D, W1E (5) | W1D → W1A → W1B → W1E → W1C | §1 items 1–15 tests; kill-switch commands (W1A T8/W1E T10); `test_shutdown_is_not_a_trip`; live at tag only |
| 2a | W2A alone | — | Suite green; aliases kept; wall-clock defaults gone (T12) |
| 2b | W2B, W2C, W2D (3) | W2D → W2B → W2C | Used-indicator fold=golden (R9); `test_every_configured_limit_reaches_risk_manager` |
| 3a | W3B alone | — | Readiness bound + `require_feed` (R8); one broker session; **no live orders** |
| 3b | INT contract edits first, then W3A alone | — | `test_live_pipeline_has_every_guard`; reconciliation/recovery; **no live orders** |
| 3c | W3C + W3D (2) | W3C → W3D | Taped paper day = journal hash; exits legal every state; live resumes at tag |
| 4a | W4C, W4B, W4D running in parallel; W4A routes last | W4C → W4B → W4D → W4A | Desk/options = end-of-wave-1 fixtures; `fee_schedule: unverified` until T13; schema snapshot last |
| 4b | W4E alone | — | UI on recorded stream; lint clean; halt control present |
| 4c | W4F alone; INT D2 deploy edits at merge | — | Suite green without Node/gateway shell; compat router deleted; auth untouched |
| 5 | W5A, W5B, W5D (3) | W5B → W5A → W5D | Latencies on golden day; broad-handler count down; `print` gone on order path |
| 6 | W3E, W3F, W3G, AI tier, W6A — **only after wave 5 green + W0 T5 baseline ruling** | per sub-plans | Set-wise = pipeline stage; sharded hash = single process. W6B deferred, not dispatched |

Capacity note: wave 1's 5-way parallelism has 42 same-wave import collisions
(brief-check) that only INT can fix at merge. If merge churn dominates, INT
may split wave 1 into two batches (W1D+W1A+W1B, then W1E+W1C) — same total
work, calmer merges. Record the choice in the ledger at dispatch.

## 5. INT between waves (serial, after every wave)

1. Merge branches in §4 order; fix listed same-wave test breakages and shims
   (shim rule: importer owner removes use; INT deletes shim when last use is
   gone, latest at 4c).
2. INT-only wiring edits for that wave (from corrections: e.g. 2b
   `startup.py:1192`/`routes/chart.py:259` limit wiring; 3b the two
   `pyproject.toml` contract edits; 4a error-shape in `fastapi_app.py`; 4c D2
   deploy/`scripts/` minimal edits).
3. Run: full suite (`-m "not live"`), `lint-imports`, ruff/mypy ratchets,
   golden-day hashes vs previous tag (any change needs a listed reason).
4. Regenerate manifest if files moved/deleted; `manifest.py --check` clean.
5. Rule on any OPEN items from `brief-check.md` due at this wave; record in
   ledger.
6. Tag `refactor-wave-<n>`; update ledger with per-task completion lines.

## 6. Stop conditions (any agent, immediately)

- Golden hash changes without a listed reason · import contract fails ·
  task needs a file another workstream owns in the same wave ·
  `check_ownership.py` fails · import-path assert fails (§2) ·
  reviewer returns spec ❌ twice on the same task.
Action: stop, write report, escalate to INT. No workarounds, no silent fixes.

## 7. What is NOT parallel

L0 (serial, INT + reviewers), all merges, all INT wiring edits, W2A, W3B,
W3A, W4E, W4F, and every wave gate. Parallelism lives only inside a wave's
implementer batch.
