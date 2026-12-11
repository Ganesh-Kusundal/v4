# Blueprint Rebaseline and Approval Record (T00)

**Date:** 2026-12-09
**Owner:** A0, lead architect and integration owner
**Blueprint:** `docs/specs/0008-tradex-convergence-execution-blueprint.md`
**Status:** T00 IMPLEMENTED and self checked. T01 dispatch is the next action.
**Scope of this record:** baseline approval only. No production code changed for this task, no service started, no broker contacted, no commit made.

## 1. Approval record

The engineer authorized implementation of the blueprint on 2026-12-09 with the instruction to start working on it. That authorization is recorded here as the approval of the recommended option in each architecture decision, because those recommendations are the ones the blueprint was written around. Any single decision can be reopened later without disturbing the rest.

| ADR | Approved option | One line basis |
|---|---|---|
| D01 Economic convergence | B | Converge callers on the existing canonical engine and delete competing economics after consumer proof. |
| D02 Time and data | B | Keep storage timestamps and add availability envelopes. |
| D03 Historical universe | A, with B allowed only for separately labeled exploratory runs | Dated evidence with strict coverage, because a survivorship biased membership set cannot support qualification. |
| D04 Multi strategy ownership | B | Same fill attributed lots, reject conflicting new opposing exposure in version one, no second cash ledger. |
| D05 Admission and durability | B | Tracked durable reservations plus one shared admission and halt coordinator. |
| D06 Execution realism | B | Explicit open high low close policy, separate stress model, named slippage, no microstructure claim. |
| D07 Workload isolation | B | One bounded local research worker with its own runtime and database, at most one running job and two queued. |
| D08 Fees | B | Evidence backed dated schedules with booked itemization, keeping the existing fee processor. |
| D09 Reference risk policy | B | Current canonical net equity for sizing, long only, no leverage. The proposed 1.5 percent open risk, 2 percent daily loss and 5 percent drawdown values still need explicit approval before they are used. |
| D10 Integration isolation | A | Approved isolated working arrangements and patch bundles, no branch proliferation. |

D09 numeric limits are not yet approved. T09, T16 and T17 must treat the proposed values as proposals until the engineer confirms them.

## 2. Source baseline

The frozen baseline archive was captured from commit `f9bf8133`. The live checkout has moved since then, so the baseline was recomputed against the current tree.

| Item | Frozen baseline | Current tree |
|---|---|---|
| Branch | `feat/intraday-edge-rebuild` | `main` |
| Head | `f9bf8133b9f1cb3e7c8150602af1d206596b2c6d` | `43bc6820` |
| New commits since capture | none | `4d78a457` (core search and lake query caching), `43bc6820` (Vibe design correction part A) |
| Files in baseline scope | 1786 | 1786 still present, none missing |
| Files changed since capture | 0 at capture | 25 |
| Tracked files in the repository | 2011 | 2011 |
| Untracked files excluding `node_modules/` and `.run-logs/` | captured in the archive manifest | 18, listed in section 5 |

### 2.1 Where the drift sits

All 25 changed files are outside every slice this blueprint leases for the first milestone.

| Area | Changed files | Leased to this plan in M0 and M1 |
|---|---|---|
| `vibe-trading/` backend, frontend and server | 19 | No. That is the A7 slice and it starts at T22, after the canonical pipeline exists. |
| `gateway/` source and tests | 5 | No. Live gateway work is out of scope for research convergence. |
| `brokers/` shared websocket helper | 1 | No. Broker adapters are preserved, not modified, by this plan. |
| `domain/`, `market_data/`, `analytics/`, `execution/`, `strategy/`, `replay/`, `runtime/`, `interfaces/`, `trading/tests/` | 0 | Yes. These files are unchanged since the capture, so the frozen findings that name them still describe the current code. |

### 2.2 Other work preserved

Three tracked files carry uncommitted changes from another writer: `brokers/src/tradex_brokers/common/ws_shared.py`, `gateway/src/tradex_gateway/config.py` and `gateway/src/tradex_gateway/live.py`. They were left untouched. No stash, no reset, no clean, no checkout of any path was run.

The untracked file `gateway/tests/test_live_stability.py` belongs to that writer as well and was not modified.

## 3. Interpreter, dependency and import origin evidence

| Evidence | Value |
|---|---|
| Interpreter | Python 3.13.5, Anaconda build, at `.venv/bin/python` |
| Installed distributions | 70 `dist-info` entries |
| Dependency lock digest | sha256 `6d53814d51356a8a6abf425bfc4edcd9dce684a3206fce372be83c63ea0dad3c` over the sorted distribution directory names |
| Import origin for `tradex_domain` | `domain/src/tradex_domain/__init__.py` in the live checkout |
| Import origin for `tradex_execution` | `execution/src/tradex_execution/__init__.py` in the live checkout |

The packages are installed in editable mode and resolve to the live checkout. This is the reason D10 option A is applied as a lease arrangement inside the live tree rather than as a separate copy of the source: a test run in a copied tree would still import the live modules, so a copied tree would not prove anything. Every test run must therefore assert its resolved import origins, and the lock digest above must be quoted in the evidence for each task.

## 4. Disposition of the AST import guard timeout

The baseline suite run recorded 43 passed and 1 failed, with `test_known_import_cycles_all_still_exist` reported as a timeout after 120 seconds. That was investigated rather than retried or waived.

| Run | Command | Result |
|---|---|---|
| Single test, isolated | `.venv/bin/python -m pytest tests/test_import_boundaries.py::test_known_import_cycles_all_still_exist -v --timeout=900 --durations=5` | 1 passed in 3.20s, test call 2.74s |
| Whole guard file | `.venv/bin/python -m pytest tests/test_import_boundaries.py -q --timeout=300 --durations=8` | 25 passed in 12.21s, slowest call 2.33s |

Disposition: the guard itself is sound and no guard was weakened. The earlier failure was a wall clock timeout of the shared 120 second limit while the whole suite was running, and that run took 343.80 seconds in total. The test walks an import graph over every Python file in sixteen package roots, so its cost depends on machine load. Under load the shared limit was exceeded. The evidence that it is not a code defect is that the same test on the same source passes in under three seconds when the machine is not saturated, and that the whole guard file passes in 12.21 seconds.

Owner of the residual risk: A0, with A8 to confirm at the first acceptance review. Correction scope if it recurs: give the boundary suite its own resource budget rather than a shared one, and record the measured baseline before changing it.

## 5. Fresh untracked inventory

The following eighteen files are untracked and were enumerated afresh, not remembered. The first seven entries are this planning effort's own deliverables.

| Path | Note |
|---|---|
| `docs/specs/0008-tradex-convergence-execution-blueprint.md` | The blueprint itself. |
| `docs/architecture-review/2026-12-09-blueprint-baseline.tar.gz` | Frozen baseline archive, all 1786 member hashes verified. |
| `docs/architecture-review/2026-12-09-trading-readiness-gates-audit.md` | The three gate audit that the blueprint revalidates. |
| `docs/architecture-review/2026-12-09-blueprint-rebaseline-t00.md` | This record. |
| `docs/architecture-review/tradex-infra.visual-check.html` and the four `tradex-infra.visual-check.*.png` files | Earlier visual check artifacts. |
| `docs/superpowers/plans/2026-12-01-gateway-quote-budget.md` | Plan written by the other writer. |
| `docs/superpowers/plans/2026-12-01-single-user-remediation.md` | Plan written by the other writer. |
| `docs/superpowers/plans/2026-11-24-tradex-complete-build.md` | Plan written by the other writer. |
| `docs/superpowers/plans/2026-11-25-news-gateway-endpoint.md` | Plan written by the other writer. |
| `docs/superpowers/plans/2026-11-26-fundamentals-layer.md.pre-merge-draft` | Draft written by the other writer. |
| `docs/superpowers/specs/2026-11-26-fundamentals-layer-design.md.pre-merge-draft` | Draft written by the other writer. |
| `recent-changes.diff` | Diff written by the other writer. |
| `skills/system/run-workflow/SKILL.md` | Skill file written by the other writer. |
| `Dependencies/nifty500_list.csv.backup` | Backup written by the other writer. |
| `gateway/tests/test_live_stability.py` | Test written by the other writer. |

## 6. Recheck of findings against the drifted files

Three findings name files that changed since the capture, so they were rechecked against the new content.

| Finding | New state of the evidence | Conclusion |
|---|---|---|
| F11, false walk forward and hardcoded elapsed time in the backend research service | `elapsed_seconds` is now measured with a timer, artifact sizes and digests are now real byte digests, the three seeded demonstration runs are gone, and the available data path now reports walk forward as unavailable with a reason. The published `walk_forward` block still slices four windows out of one equity curve and reports `n_windows`, `profitable_windows` and `consistency_rate` from it, and the `load_data` tool trace still hashes `String(minLen)` as its result hash. | Still open. The false walk forward claim and the fabricated tool trace hash survive. The task cards that retire this path are unchanged. |
| F12, predefined demonstration runs and no honest research journey | The seeded demonstration runs were removed. The research journey still has no single honest screen to strategy path with coverage exclusions and qualified results, and the backend still computes its own financial results. | Still open, with one sub item already fixed by the other writer. The fix is not to be redone. |
| F18, non reproducible manifests | The manifest still reports a fixed seed of 42 and an engine version string, and the tool trace result hashes are not derived from the artifacts they describe. | Still open. |

The remaining findings F1 through F10, F12 to F17 and F19 name files that did not change since the capture, so their frozen evidence still describes the current source. They were not re measured at runtime in this task, and no finding is claimed as fixed.

## 7. Working arrangement for the first milestone

D10 option A is applied as follows.

1. Work happens in the live checkout, because editable installs make any other copy a fiction during test runs. Every test run asserts its resolved import origins and quotes the dependency lock digest from section 3.
2. Write ownership is limited to the leased paths in the blueprint's shared file lease matrix. The other writer's slice, which is `brokers/`, `gateway/` and `vibe-trading/`, is not touched by this milestone.
3. No commits, pushes, stashes, resets, cleans or branch deletions are performed. Work is delivered as patch bundles plus a freshly enumerated untracked file list.
4. Agents that run in parallel receive disjoint write sets and separate scopes. The blueprint's schedule has no same owner overlap.
5. A task that cannot find a genuine recorded input is recorded as blocked with an explicit unavailable record. No substitute data is created.

## 8. Status ledger after T00

| Task | Owner | Status | Note |
|---|---|---|---|
| T00 | A0 | IMPLEMENTED, self checked | Awaiting A8 confirmation at the first review. |
| T01 | A0 | READY to dispatch | Shared schemas are the foundation for every later task. |
| T02 | A6 | PLANNED, blocked on T01 | Depends on the approved contracts. |
| T19 | A5 | PLANNED, blocked on T01 | Depends on the approved contracts. |

Every other task stays PLANNED with its original blockers.

## 9. What is still not done

No production code has changed. No service has been started. No broker connection has been made. The blueprint itself has not had an independent critique pass. The research gates are still not met, and the findings F1 through F19 are all still open.
