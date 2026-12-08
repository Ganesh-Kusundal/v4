# Spec 0007 P6 scoped-slice evidence (2026‑12‑08)

Scope: dirty tree = P6 slice commits on `feat/intraday-edge-rebuild`
(version single-source + AlphaZoo honesty). No service started, no broker
contacted.

## What shipped

| Item | Surface |
|---|---|
| Version single-source | `backend/services/version.ts` reads `package.json`; health, system-update and backtest reproducibility stamps use it (health test pins equality with package.json) |
| AlphaZoo honesty | Bench/compare jobs now report `meta.degraded: true`, `fetched_instruments: 0`, and `source: "catalog_base"` on results/rows — the UI's existing degraded/coverage notice renders them as catalogue reference values, not computed coverage |

## Verification (2026‑12‑08, local Node 22)

| Check | Result |
|---|---|
| Backend TS (`tsx --test backend/__tests__/*.test.ts`) | **303 passed** |
| `tsc --noEmit` | Pass |

Frontend vitest was last run at the P5 boundary (1065 passed); P6 touched
no frontend code.

## Deferred with rationale (see plan)

- `api.ts` facade split — mechanical, high churn, no behaviour gain now.
- Dead connector profiles (`alpaca_paper`, `binance_readonly`) — product
  decision; live path is gateway-only but settings UI/tests reference them.
- Pixel Office — stays gated.
- Live smoke per touched page, clean-clone compose, Python 3.12 CI —
  operator-gated (need booted stack / CI).
