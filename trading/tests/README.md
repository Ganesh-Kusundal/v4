# trading/tests — cross-package suites only

Tests that need more than one package live here:

- `contracts/` — parity and provenance gates across packages
- `datalake/` — lake storage, fetch and sync
- `integration/` — end-to-end flows
- `interface/` — API routes against a booted app
- `parity/` — backtest/live parity
- `scripts/` — repo scripts
- `fixtures/`, `risk_support.py`, `conftest.py` — shared helpers (the moved
  suites still import `trading.tests.risk_support`)

A test of one package belongs in `<package>/tests/` (`runtime/tests`,
`execution/tests`, `strategy/tests`, `analytics/tests`, `application/tests`,
`replay/tests`, `reactive/tests`). Indicator goldens are in
`analytics/tests/goldens/`.
