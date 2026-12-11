# W6B — Point-in-time universe (DEFERRED, wave 6)

Consolidated brief. Sources: master plan §0.4 (W6B row: deferred by owner 2026-12-11, T05),
§0 (T05 blocked on external evidence), §4 (wave 6, "W6B deferred"), `corrections.md` Part 2 (D8:
W6B is wave 6 and deferred), `review.md` §F. Part 2 wins. **This brief states the approach only;
no data work starts until the owner un-defers it and the source is verified.**

## Wave / gate / merge order / live trading

| Item | Value |
|---|---|
| Wave | 6, **deferred** (§0.4: "wave 6, deferred by owner 2026-12-11"; §4 gate row: "W6B deferred") |
| Gate | None until un-deferred. Interim behaviour (already live from W3E, wave 6): every result records the universe snapshot date and is labelled survivorship-biased |
| Merge order | N/A while deferred. When un-deferred: after W3E (the label it replaces is W3E T3's) |
| Live trading (R6/D7) | No live-trading impact: research-data correctness only. Until un-deferred, results that use today's Nifty 500 for a past window must be read as survivorship-biased |

## Files (manifest counts by action, grouped by dir; co-owners)

**0 manifest rows name W6B** (verified by grep over `file-manifest.csv`) — OPEN 1. When un-deferred,
the sub-plan registers rows; expected areas (from §0.4, not yet owned): the universe loader
(`tradex_domain.universe` / `Dependencies/nifty*_list.csv` today), a dated-membership store in the
lake (`market_data`, via `LakeWriter`), and the experiment-store keying (W3A T8 `spec_hash` + lake
snapshot id — the snapshot id is what makes a result reproducible).

## Consumes / Produces

**Consumes (deferred approach, §0.4):** today's Nifty 500 list as the starting point; the index
provider's published inclusion/exclusion notices; old index factsheets for spot-checks.

**Produces (when un-deferred):** dated Nifty 500 membership (point-in-time universe) keyed by date,
so a backtest over a past window screens the constituents that existed then.

**Produces today (interim, not W6B's code):** the survivorship label + snapshot date on results —
owned by W3E T3 (wave 6) per §0.4 ("label test now (W3E)", i.e. wave 6 under D8).

## Approach (stated, not scheduled)

1. Start from today's Nifty 500 composition.
2. Replay the index provider's published inclusion/exclusion notices **backwards** to reconstruct
   dated membership.
3. Spot-check known dates against old factsheets to validate the reconstruction.

## Tasks

- [ ] **T1 (DEFERRED)** Verify the source before relying on it: **source and coverage are unverified**
   (§0.4). Confirm the notices exist for the full lake window, are complete (every change published),
   and are machine-readable. *Test: no named test — gate: a written source/coverage verdict; if the
   notices are incomplete, W6B stays deferred or the approach changes (owner decision).*
- [ ] **T2 (DEFERRED)** Reconstruct dated membership by backwards replay (steps 1–3 above); spot-check
   against factsheets at known dates. *Test: no named test in the plan — gate: spot-checks pass at
   every checked date; the sub-plan names the test when un-deferred.*
- [ ] **T3 (DEFERRED)** Wire dated membership into runs so the experiment store keys results by
   universe snapshot date, and retire the survivorship-biased label for windows the reconstruction
   covers. *Test: no named test — gate: a past-window result no longer carries the label (W3E T3's
   gate, inverted).*

## Shims

None. Today's static universe files stay until T2 lands; no alias is left behind them.

## Review disposition

| Item (review.md) | Disposition |
|---|---|
| §F "W6A, W6B — remove from this plan; separate projects" | Not followed: owner kept them at wave 6 (D8); W6B additionally **deferred** (§0.4 owner decision 2026-12-11) |
| Master §0 blocked list: T05 historical membership blocked on external evidence | Consistent: deferred until T1 verifies the evidence exists |

**OPEN 1** — Ownership & source: no manifest rows, and the notice source/coverage is unverified
(§0.4: "confirm before relying on it"). Needed to un-defer: (a) T1's written verdict, (b) INT
registers file ownership, (c) the owner lifts the deferral. Until then every past-window result is
labelled survivorship-biased (W3E T3) — that label is the only W6B-related behaviour that ships.

## Handoff checklist (master §2)

While deferred, W6B's only deliverable is this brief — no code, no hand-off gate. When un-deferred,
the standard §2 protocol applies unchanged:

- [ ] Own environment: worktree + `uv sync --frozen`; `tradex_domain.__file__` path assert passes.
- [ ] `check_ownership.py W6B <base-commit>` clean (rows registered per OPEN 1); `lint-imports` clean.
- [ ] `ruff_ratchet`/`mypy_ratchet` not raised; owned pytest + `tests/golden -m "not live"`.
- [ ] Fresh reviewer before merge; hand-off states which windows lose the survivorship label and
  which (outside verified coverage) keep it.
