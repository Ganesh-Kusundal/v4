# W3G — Modelled-depth fills (wave 6, short brief)

Consolidated brief. Sources: master plan §0.4 (W3G row, Q5), §4 (wave 6), `corrections.md` Part 1
(`fill_model` field → W2A; C6 golden-hash note is W3A's) and Part 2 (R2–R4: `fill_sources.py`
ownership chain W1A→W3A→W3G→W5B in the brief's listing — manifest order is W1A W3A W3G W5B with waves
1 3b 6 5, i.e. W5B wave 5 precedes W3G wave 6; R10 journal-event declaration; **D8: wave 6**),
`review.md` §F (defer), manifest. Part 2 wins.

## Wave / gate / merge order / live trading

| Item | Value |
|---|---|
| Wave | **6** (D8) |
| Gate | Wave-6 gate (§4): results labelled by fill model; the two named tests below |
| Merge order | After wave 5 on shared files (`fill_sources.py` last touched by W5B in wave 5, then W3G) |
| Live trading (R6/D7) | After the 4c gate: **yes, at a tag**. Modelled-depth is a simulation fill source — it never reaches a venue (`ExecutionEngine.submit` stays the only path) |

## Files (manifest counts by action, grouped by dir; co-owners)

Only 3 rows list W3G:

| File | Action | Co-owners (in order) | Waves |
|---|---|---|---|
| `execution/src/tradex_execution/fill_sources.py` | modify | W1A → W3A → W3G → W5B | 1 3b 6 5 |
| `execution/src/tradex_execution/slippage.py` | modify | W1A → W3G → W5B | 1 6 5 |
| `runtime/src/tradex_runtime/paper_book_fill_source.py` | move → `execution/src/tradex_execution/paper_book_fill_source.py` | W3A → W3G | 3b 6 |

## Consumes / Produces

**Consumes:** the existing slippage family incl. market impact (`execution/slippage.py`),
`SimulatedFillSource` and `PaperBookFillSource` (the latter moved here by W3A T12 in wave 3b — W3A
co-owns `fill_sources.py` for exactly this); the `fill_model` field on fills, declared by W2A in
wave 2a (Part 1 row) / declared with the later-wave events by W2A T11 (Part 2 numbering) — W3G sets
it, it does not declare it. Any *new* journal event needed here is requested from INT (Part 2 item 12).

**Produces:** `ModelledDepthFillSource(spread_model, participation_cap, slippage)`; every fill event
carries `fill_model`; results labelled with the fill model that produced them (§0.4).

## Tasks

- [ ] **T1 (wave 6)** `ModelledDepthFillSource` built from the existing slippage models (spread from
  OHLCV, participation cap) — no second economics implementation (Q4). *Test: `test_fill_never_better_than_bar_range`.*
- [ ] **T2 (wave 6)** Label every result/fill with its fill model. *Test: `test_result_labels_fill_model`.*
- [ ] **T3 (wave 6)** Property check: a tighter spread model never worsens PnL (§0.4 proof).
  *Test: property test as named in §0.4 (no function name given — gate: the property holds on the
  golden days; if it cannot be made to fail/pass deterministically, report BLOCKED per §0.3 rules).*

## Shims

The `paper_book_fill_source.py` move (W3A, wave 3b) leaves whatever re-export W3A/R2–R4 required at
the old path; W3G removes remaining uses in its own files and lists the shim for INT to delete when
its last use is gone (Part 2 shim rule, at the latest 4c — wave-5/6 residue goes to INT between waves).

## Review disposition

| Item (review.md) | Disposition |
|---|---|
| §F W3E/W3F/W3G new product, not refactor | Deferred wave 6 (D8), kept in the grand plan by owner decision after the refactor is green |
| §B domain-support E4: W3G adds journal events but owns neither `events.py` nor the allowlist | Fixed (Part 2 item 12): W2A declares all later-wave events + `fill_model` in wave 2a; anything discovered later is requested from INT. W3G edits no event definition |
| §C1 wave labels | Fixed by D8: wave 6 |

No OPEN items. Note the manifest waves string (`1 3b 6 5`) puts W5B's wave-5 edit before W3G's
wave-6 edit on `fill_sources.py` despite W5B being listed last — owners are in order, waves are the
sequence; no conflict.

## Handoff checklist (master §2)

- [ ] Own environment: worktree + `uv sync --frozen`; `tradex_domain.__file__` path assert passes.
- [ ] `check_ownership.py W3G <base-commit>` clean; `lint-imports` 0 violations.
- [ ] `ruff_ratchet`/`mypy_ratchet` not raised; `pytest execution/tests tests/golden -m "not live"`
  (golden hashes must not change — behaviour of existing fill sources is unchanged; a hash change
  needs a written reason per Global Constraints).
- [ ] Fresh reviewer before merge. Hand-off lists tests broken but not owned and any shim found.
