# Complexity ceilings (lowered 2026-12-16)

Remediation Task 6 split the four largest functions, so the three ruff
ceilings in `pyproject.toml` now equal the worst function left in `src/`.
`tests/test_complexity_gate.py` holds them; raising one needs a new note here.

| Rule | Was | Now | Worst function now |
|------|-----|-----|--------------------|
| `max-complexity` (C901) | 300 | 47 | `RiskManager.check`, `execution/src/tradex_execution/risk.py` |
| `max-branches` (PLR0912) | 300 | 50 | `RiskManager.check` |
| `max-statements` (PLR0915) | 850 | 160 | `_boot_tail`, `runtime/src/tradex_runtime/startup.py` |

What moved:

| Function | Complexity before | After |
|----------|-------------------|-------|
| `ws_stream` (`routes/stream.py`) | 282 | wrapper; worst method `_handle_message` 35 |
| `create_chart_router` (`routes/chart.py`) | 52 | under 20 |
| `_boot_tail` (`startup.py`) | 71 | 41 |
| `_run_pipeline_body` (`engine.py`) | 50 | 34 |

Next candidates, in order: `RiskManager.check` (47), `_boot_tail` (41),
`run_writer` in `routes/stream_connection.py` (36).
