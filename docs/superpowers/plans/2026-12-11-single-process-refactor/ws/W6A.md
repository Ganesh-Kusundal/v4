# W6A — Derivatives (wave 6, own sub-plan)

Consolidated brief. Sources: master plan §0.4 (W6A row, Q6), §4 (wave 6, "own sub-plan"),
`corrections.md` Part 2 (**D8**: W6A is wave 6 with its own sub-plan; reviewer asked to remove it,
owner kept it), `review.md` §F, `verify/data-gateway.md` (expired contracts), manifest (0 rows).
Part 2 wins. **W6A has no tasks in the master plan beyond §0.4's row — its sub-plan is written
when wave 6 starts, from the §0.4 shape below.**

## Wave / gate / merge order / live trading

| Item | Value |
|---|---|
| Wave | 6, own sub-plan (§0.4/§4) |
| Gate | "Own sub-plans" (§4 wave-6 gate) — sub-plan acceptance criteria, not yet written |
| Merge order | After wave 5 (`W5B → W6A` edge, §4 graph); derivatives work builds on W4C options math |
| Live trading (R6/D7) | After the 4c gate: **yes, at a tag**, but only for what the sub-plan proves; the lake is equity-only until W6A lands it |

## Files (manifest counts by action, grouped by dir; co-owners)

**0 manifest rows name W6A** (verified by grep over `file-manifest.csv`). Candidate areas the
sub-plan must claim ownership for (INT adds rows before wave 6 starts — OPEN 1):

- `domain/` — `Instrument.underlying`, `Future`/`Option`/`OptionChain` already exist (§0.4 Q6).
- `market_data/` — lake partitions for futures/options incl. expired contracts (today the lake is
  equity-only; `gateway/.../expired.py` history moved to `market_data/expired.py` by W3B in 3a).
- `analytics/.../options/` — options math from W4C, reused (§0.4).
- `runtime/` / `application/` — cross-instrument `MarketView.at(ts)`.

## Consumes / Produces

**Consumes:** W4C options math (wave 4a); W3B's `ExpiredService` home in `market_data`; the one
pipeline and `MarketView` (W4B/W3A shapes).

**Produces (per §0.4):** `Instrument.underlying`; lake partitions for futures and options (incl.
expired contracts); `MarketView.at(ts)` giving causally aligned bars across linked instruments;
options math from W4C. Starts with a read-only check of what each broker actually serves historically.

## Tasks

- [ ] **T1 (wave 6, in the sub-plan)** Read-only broker-coverage check: what each broker serves
  historically for futures/options (incl. expired contracts), recorded before any lake design.
  *Test: no named test — gate: the check's written findings (from §0.4 "starts with a read-only
  check"); no fabricated history.*
- [ ] **T2 (wave 6, in the sub-plan)** `Instrument.underlying` + derivative lake partitions incl.
  expired contracts. *Test: no named test yet — the sub-plan names them; gate: partitions are
  written only through `LakeWriter` (W1B single-writer rule still holds).*
- [ ] **T3 (wave 6, in the sub-plan)** `MarketView.at(ts)` causally aligned across linked
  instruments, usable by strategies in one run. *Test: no named test yet — gate: sub-plan criteria;
  no look-ahead (a derivative bar at `ts` never sees its underlying's later bar).*

## Shims

None specified yet; the sub-plan follows the Part 2 shim rule (re-export at old path while an
outside importer exists; INT deletes when the last use is gone).

## Review disposition

| Item (review.md) | Disposition |
|---|---|
| §F "W6A, W6B — remove from this plan; separate projects" | Not followed: D8 keeps them in the grand plan at wave 6, W6A with its own sub-plan (owner decision, Part 2 scope table) |
| §B data-gateway: expired-contract routes/serving (`/v1/expired/*`) have no core route until W3B T10 | Fixed upstream for serving; historical *storage* of expired contracts is W6A's T2 |

**OPEN 1** — Ownership: no manifest rows. Needed before wave 6: INT registers W6A rows (or the
sub-plan's file list) in `manifest.py` and re-runs `--check`. **OPEN 2** — No acceptance tests are
named anywhere for W6A; the sub-plan must name them (its §4 gate is "own sub-plans" only).

## Handoff checklist (master §2)

- [ ] Sub-plan written and reviewed before code (own sub-plan, §0.4); ownership rows registered (OPEN 1).
- [ ] Own environment per wave-6 start: worktree + `uv sync --frozen`; path assert passes.
- [ ] `check_ownership.py W6A`, `lint-imports`, `ruff_ratchet`/`mypy_ratchet`, owned pytest +
  `tests/golden -m "not live"` — all clean at hand-off.
- [ ] Fresh reviewer before merge. Hand-off lists tests broken but not owned and any shim left.
