# Spec 0007 P4 exit evidence (2026‑12‑08)

Scope: dirty tree = P4 commits `5a438fbc..b9958a51` on
`feat/intraday-edge-rebuild`. No service started, no broker contacted, no
order sent to a venue (confirm tests mock core HTTP).

## What shipped

| Task | Commit | Surface |
|---|---|---|
| 1 | `5a438fbc` | One proposal store: chat `propose_order` pending reads go through the shared file-backed store; private pending map deleted |
| 2 | `ad0de959` | Upload reads confined by realpath (symlink escape refused) |
| 3 | `b9958a51` | LLM usage counters (`settings/usage`) recorded at usage sites, persisted, rehydrated |

## Verification battery (2026‑12‑08, local Python 3.13 / Node 22)

| Check | Result |
|---|---|
| Backend TS (`tsx --test backend/__tests__/*.test.ts`) | **301 passed** |
| Frontend vitest | **1059 passed** (111 files) |
| Python agent + DuckDB guard suites | **199 passed** |
| `lint-imports` | 16 kept, 0 broken |
| `tsc --noEmit` | Pass |
| `git diff --check` | Pass |

Confirm-path coverage: success, refusal passthrough, token reuse, expiry,
uncertain-reconcile (existing `orderConfirm`/`uncertainSubmission` suites),
plus the new shared-store pending/consumed assertions. SQL guardrail
coverage rides the DuckDB service suites above.

## Known residuals

- Gemini-stream usage recording sums per-chunk `usageMetadata`; if a
  provider repeats cumulative totals per chunk this overcounts. OpenRouter
  per-call totals are exact.
- Proposal store file default lives under cwd `.data/`; compose sets
  `ORDER_PROPOSAL_PATH` under the mounted `.data` volume.
- Browser golden paths, clean-clone compose boot, booted crash drill and
  Python 3.12 CI evidence remain operator-gated (see P3 evidence doc).
