# parity_lab — Replay Desk

Standalone causal-replay engine + web UI. One decision engine
(`parity.engine.ParityEngine`, a faithful port of v2's
`IntradaySession.on_bar_closed` calling the same v2 primitives), fed by
three interchangeable drivers: batch replay, incremental live-step, and
the Replay Desk HTTP server. Replay, backtest and live produce identical
fills by construction — only bar source and feed timing differ.

## Layout

    parity/tape.py      append-only JSONL bar tape + v2-identical 5m grouper
    parity/lake.py      lake parquet access (PARITY_LAKE env override)
    parity/engine.py    ParityEngine — causal decision loop, intents -> fills
    parity/drivers.py   replay_fills / feed_seq / to_fills
    parity/live.py      LiveSession — readiness-gated incremental feed
    serve_ui.py         Replay Desk server (stdlib http.server)
    ui/index.html       Replay Desk frontend
    data/cases.jsonl    seeded symbol-day cases
    tests/              engine parity + endpoint tests
    tools/parity_check.py  audit vs the v2 reference worker

## Run the desk

    /Users/apple/Downloads/v2/.venv/bin/python serve_ui.py --port 8790
    # -> http://127.0.0.1:8790/

Endpoints: `/api/cases`, `/api/bars?symbol&day&tf`,
`/api/replay?symbol&day&entry_start&mult&nsym`. Results cached in
`.cache/ui/` (24h). Bars come from the lake via `parity.lake`
(`PARITY_LAKE=/path/to/ohlcv`, default `v4/data/ohlcv`).

## Tests

    /Users/apple/Downloads/v2/.venv/bin/python -m pytest tests/ -x -q

`test_parity.py` verifies engine == v2sim_worker fill-for-fill on real
symbol-days (the worker lives at /tmp/candle_viewer (live) or v4/tmp/tradex_tmp_backup_2026-12-23/candle_viewer (backup) — dev-only reference,
not an app dependency). `test_serve.py` covers the desk endpoints.

## Guarantees

- Causality: truncated feeds produce identical fill prefixes.
- Restart: LiveSession rebuilds from the JSONL tape alone.
- Determinism: same inputs -> byte-identical transactions.
- Fill model: T+6 1m-open entries and exits (TSL exits included; they are
  no longer booked at the stop level, so fills differ from v2 on TSL exits),
  full charge stack.

## Session bars only (2026-12-26)

`parity/lake.py` drops any bar stamped 15:30 or later and reads `kind` "EQ" as equity. The lake has a stray
15:30 bar on 229 days of 2022, 2024 and 2026 (in 2026 it is the 10:00 bar stamped 5.5 hours late) and stores
2026-12-16 after 12:23 as "EQ". `tests/test_lake.py` pins both. `data/cases.jsonl` was recomputed on the fix
(30 of 559 cases changed; the previous file is `cases.jsonl.bak-1530-bar`). `.cache/*.pkl` holds what `load_1m`
read: delete it after changing `read_1m`.
