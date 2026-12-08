# Inc7 remainder audit (2026-12-08, HEAD accf4c84)

Scope: modernization plan Increment 7 open items plus replan section (f)
follow-ups. Each item is classified code-actionable now, operator-gated,
or resolved. No live/broker exercise is authorized by this audit.

## Inc7 items

| Item | Verdict | Evidence |
|---|---|---|
| Browser golden paths (propose -> confirm -> observed order, uncertain-submission recovery, cancel, stale-feed, subscription ack, history gaps, honest unavailable states) | Operator-gated | Needs a booted paper stack; plan line 249 requires explicit approval before any live/broker exercise. Code paths are unit-covered (order proposals, SHORT fixes, typed unavailable shapes); the browser-level run itself is not done. |
| Clean-clone compose boot | Operator-gated | Needs secrets present by name (`TRADEX_API_KEY`, `BFF_TOKEN`, `GATEWAY_API_KEY`) and a clean clone; cannot run in this tree without operator approval. |
| Python 3.12 CI/container parity | Operator-gated | Needs CI or a container run; local interpreter is 3.13. No code action available here. |
| Crash drill on booted paper stack | Operator-gated | Same stack-boot approval as golden paths. Crash/restart unit suites already pass (94 tape/crash-restart at the Dec 8 recount). |
| Full selected-suite run with fresh counts | Done (recurring) | Battery rerun at accf4c84: backend TS 276/276, frontend 1059/1059, lake Python 63/63, lint-imports 16/16. |

Checkbox reconciliation: the Inc7 boxes in the plan were checked when the
code landed, while the status header says the browser and compose items
remain open. Both statements are now made precise: code landed, evidence
runs remain open. The header is updated to say so; boxes stay checked for
code, with this audit carrying the evidence-run remainder.

## Replan (f) follow-ups

| Item | Verdict | Evidence |
|---|---|---|
| Ratify spec 0006 and commit spec docs | Resolved | `16519004`: specs 0005/0006/0007 tracked, 0006 Implemented. |
| Task 11 Step 3 live smoke outputs not recorded | Operator-gated | Rerunning the smoke needs the stack; outputs were not committed at 7cd85216. |
| Task 7 shape gap (`intradayWorkspace.test.ts` missing) | Code-actionable | `syncToCore` lives in `backend/services/intradayEdge.ts:1431`; `coreClient.workspace.test.ts` covers the client side. A dedicated workspace suite is still missing; amend-or-test decision owed. Not started here to keep this audit read-only. |
| Bridge script removal | Resolved | `d8234f89`: script and spawn path deleted after golden parity. |
| Corporate action store seeding | Operator-gated | `restrictions.py:8` production note stands: store starts empty, Gate 3 corporate-action leg unverified until seeded from a maintained source (spec 0007 follow-up). Needs an operator source decision, not code. |
| P1 latency note as Inc6 input | Partially actionable | P1 exit timings exist only as suite durations (lake set 63 cases in ~100s local). A real latency note needs the stack; Inc6 baseline remains operator-recorded workload first. |

## Inc6 note

Unchanged: evidence-gated by design. First step is the operator recording
the workload; no code changes until a baseline exists per candidate.

## Recommended next operator actions

1. Approve a paper-stack boot (sets the env names above) to run browser
   golden paths, the crash drill, and the clean-clone compose check.
2. Record the Inc6 workload, or explicitly defer Inc6.
3. Pick a corporate-action source for seeding, or accept the unverified
   Gate 3 leg in writing.
4. Decide amend-versus-test for the Task 7 workspace suite gap.
