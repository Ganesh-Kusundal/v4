# Spec 0007 P5 exit evidence (2026‑12‑08)

Scope: dirty tree = P5 commits `1429d633..5c19350c` on
`feat/intraday-edge-rebuild`. No service started, no broker contacted.

## What shipped

| Task | Commit | Surface |
|---|---|---|
| 1 | `1429d633` | Relay regression pin: late subscriber receives cached last quote; idle upstream closes after grace |
| 2 | `5c19350c` | Dashboard headline indices overlay live `IDX:` quotes (IN scope, synthetic rows untouched, LIVE badge); 30s REST fallback polling while socket not live |

Already in tree before P5 (verified, not rebuilt): ref-counted `/ws/ticks`
relay onto one gateway `/v1/stream` link with ticket/loopback auth, and the
`useLiveQuotes` hook used by Intraday Edge (whose 30s refresh loop remains
the fallback there).

## Verification battery (2026‑12‑08, local Node 22)

| Check | Result |
|---|---|
| Backend TS (`tsx --test backend/__tests__/*.test.ts`) | **302 passed** |
| Frontend vitest | **1065 passed** (112 files, incl. 6 new liveIndices tests) |
| `tsc --noEmit` | Pass |

## Options Lab: documented deferral

Options Lab is a manual payoff analyzer: `entry_spot` is a typed parameter
(default 100) with no underlying instrument identity to subscribe to, and
its chain table is an on-demand US/Yahoo REST fetch (no polling loop to
migrate). Overlaying gateway `IDX:`/`NSE:` quotes would require inventing
a symbol contract the page does not have. Left unchanged deliberately; if
a symbol selector is added later, the same `useLiveQuotes` overlay applies.

## Still operator-gated

Browser golden paths on a booted stack, clean-clone compose boot, Python
3.12 CI evidence — unchanged from the P3/P4 notes.
