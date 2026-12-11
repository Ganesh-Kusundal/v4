# W5B — Broad-handler ratchet (wave 5)

Consolidated brief. Sources: master plan §4/§5 (W5B), §2 (handoff), `corrections.md` Part 2
(R2–R4 ownership: `fill_sources.py` chain W1A→W3A→W3G→W5B), `review.md` §B/§F,
`verify/data-gateway.md` (`scripts/mypy_ratchet.py:36,38`), `verify/brokers.md` (proto row),
`verify/tests.md` (docs/comments in W5B trees), `file-manifest.csv`. Part 2 wins.

## Wave / gate / merge order / live trading

| Item | Value |
|---|---|
| Wave | 5 (first merge of the wave) |
| Gate to leave the wave (§4) | Broad-handler count lower than at W0 (shared wave-5 gate) |
| Merge order | **W5B**, W5A, W5D (§4). Also the last owner before wave 6 on shared files (`fill_sources.py` W3G wave 6 follows W5B) |
| Live trading (R6/D7) | After the 4c gate: **yes, at a tag** |

## Files (manifest counts by action, grouped by dir; co-owners)

257 rows list W5B, all `modify`. W5B is the *final* owner in wave 5 on each; earlier owners moved
code through these files in waves 1–3b (and W3G touches 2 of them again in wave 6).

| Dir | modify | Earlier co-owners |
|---|---|---|
| `brokers/` (`pyproject.toml` 1, `src/tradex_brokers` 67, `tests` 55) | 123 | W1D |
| `execution/` (1 + `src` 24 + `tests` 20) | 45 | W1A; `fill_sources.py` also W3A→**W3G (6)**→W5B, `slippage.py` W3G (6) |
| `strategy/` (1 + `src` 38 + `tests` 9) | 48 | W2C |
| `runtime/` (1 + `src` 11 + `tests` 10) | 22 | W1A, W3A, W3B (1) |
| `reactive/` (1 + `src` 4 + `tests` 4) | 9 | — (W5B sole; `trading/tests/reactive` below) |
| `scripts/ruff_ratchet.py`, `scripts/mypy_ratchet.py` | 2 | — (W5B sole) |
| `trading/tests/reactive/**` | 8 | — (W5B sole; tests stay put per D9) |

Note: `interfaces/.../routes/stream*.py` and `pipeline.py` (named in master §5 W5B as "clear the
order path first") are **not** W5B-owned rows — stream is W3D/W4A's, pipeline is W3A's. See OPEN 1.

## Consumes / Produces

**Consumes:** the post-4c tree (gateway gone, so `mypy_ratchet.py`'s gateway paths are stale);
W0's broad-handler baseline count; the `ruff_ratchet.py` pattern to model the new script on.

**Produces:** `scripts/broad_handler_ratchet.py` with a committed baseline strictly lower than W0's;
cleared broad handlers in W5B-owned trees, order path first (`execution/engine.py` and the other
W5B-owned order-path files); ratchet scripts pointing at packages that exist.

## Tasks

- [ ] **T1** Write `scripts/broad_handler_ratchet.py` modelled on `ruff_ratchet.py`; record the W0
  broad-handler count as the starting baseline. *Test: no named test — gate: the script runs and
  reports the count; baseline committed.*
- [ ] **T2** Clear broad handlers in W5B-owned trees, order path first (`execution/src` incl.
  `engine.py`, then `runtime/src`, `strategy/src`, `brokers/src`, `reactive/src`), until the ratchet
  baseline is lower than at W0. Behaviour-preserving: narrowing an `except` must not change what the
  order path does on failure (kill-switch/journal semantics are W1A's, already locked by tests).
  *Test: no named test — gate: §4 wave-5 gate (count lower than W0) + owned suites green. Handlers
  in non-owned files (`routes/stream*.py`, `application/.../pipeline.py`) are listed for their owners,
  not edited (OPEN 1).*
- [ ] **T3** Fix `scripts/mypy_ratchet.py:36,38` — it names the moved/deleted gateway package
  (`gateway/src/tradex_gateway`, deleted at 4c); point it at the surviving packages.
  *Test: no named test — gate: `scripts/mypy_ratchet.py` runs clean against the post-4c tree and the
  mypy baseline does not rise.*
- [ ] **T4** Skip generated files in the ratchets: `brokers/**/proto/*_pb2.py` (generated, §brokers
  "rows whose action is wrong") must not be counted or edited by hand.
  *Test: no named test — gate: ratchet output contains no `*_pb2.py` path.*
- [ ] **T5** Update stale `trading/tests` path comments inside W5B-owned source files
  (`strategy/src/.../core/{scanner,sizing,spec_validator}.py`, `runtime/.../replay_controller.py` —
  listed in `verify/tests.md`). Under D9 tests stay under `trading/tests/`, so most mentions remain
  true; fix only ones naming moved/deleted files. *Test: no named test — gate: `git grep` in owned
  trees shows no comment naming a deleted path.*

## Shims

None left. If a T2 narrowing forces a signature change on a shared helper, W5B stops and reports to
INT (ownership rule) rather than shimming. Shims left by earlier waves on W5B files are INT's to
delete at their last use (Part 2 shim rule) — listed in the hand-off if found.

## Review disposition

| Item (review.md) | Disposition |
|---|---|
| §B data-gateway: `scripts/mypy_ratchet.py:36,38` names moved/deleted packages, is W5B (wave 5) | Fixed: T3 |
| §B brokers: generated `proto/*_pb2.py` that W5B must skip | Fixed: T4 |
| §B tests (wave 5): W5B edits `src/` trees with 1,018 test→source import pairs; `trading/tests/reactive/` has no owner before wave 5 | Fixed by D9 (no test move, so no rebase problem) + manifest: reactive tests are W5B's rows (Files table). Behaviour-preserving edits only (T2) |
| §B tests: source comments naming `trading/tests` paths in W5B trees | Fixed: T5 (narrowed by D9) |
| §F "24 workstreams with a fresh reviewer each" over-scoped | Not a W5B task change: reviewer protocol is master §2 (integrator's call). W5B's own scope (ratchet + clearing) is unchanged |

**OPEN 1** — Master §5 W5B says "clear the order path first (`engine.py`, `stream` modules,
`pipeline.py`)", but `routes/stream*.py` (W3D/W4A) and `application/.../pipeline.py` (W3A) are not
W5B-owned manifest rows. Needed: INT confirms W5B clears only its own trees and lists the rest for
their owners, or grants temporary cross-ownership at the wave-5 merge. T2 as written assumes the former.

## Handoff checklist (master §2)

- [ ] Own environment: worktree + `uv sync --frozen`; `tradex_domain.__file__` path assert passes.
- [ ] `check_ownership.py W5B <base-commit>` clean; `lint-imports` 0 violations.
- [ ] `scripts/ruff_ratchet.py`, `scripts/mypy_ratchet.py` and the new `broad_handler_ratchet.py`
  all pass at the lowered baseline; no baseline rises.
- [ ] `pytest` over owned test paths (`brokers/tests`, `execution/tests`, `strategy/tests`,
  `runtime/tests`, `reactive/tests`, `trading/tests/reactive`) + `tests/golden -m "not live"`.
- [ ] Fresh reviewer reads the diff against this brief before merge.
- [ ] Hand-off lists: broad handlers found in non-owned files (OPEN 1), tests broken but not owned,
  any shim found. No file outside W5B ownership edited.
