# W6A sub-plan — Derivatives (wave 6)

Written before the code, as §0.4 and the wave-6 gate ("own sub-plans") require. It closes
the lane brief's two OPENs: **OPEN 1** (no manifest rows) is closed by registering W6A in
`manifest.py` — four rules plus `W6A: "6"` in `WAVE`; **OPEN 2** (no acceptance tests) is
closed by naming a test per task below.

## Scope, and what it does not claim

W6A lands the *storage and read shape* of derivative history, and the cross-instrument read a
derivative strategy needs. It does not claim a broker serves that history — T1 measures it —
and it does not build a chain loader, a roll schedule, or margin maths. The lake was
equity-only; after W6A it is equity **and** derivative contracts, as separate keys.

## Tasks and acceptance tests

| Task | Change | Acceptance test |
|---|---|---|
| T1 | Read-only broker-coverage check (Dhan/Upstox: futures, options, expired contracts) | The finding is written in §T1 findings; no fabricated history. Script: `scripts/check_derivative_coverage.py` |
| T2 | `InstrumentId.underlying` (exists: `domain/…/value_objects.py`), derivative lake partitions incl. expired contracts | `market_data/tests/test_derivatives.py` — contract key ≠ underlying, expired round-trip, two strikes do not mix, equities refused, one timeframe per file |
| T3 | `MarketView.at(ts)` — causally aligned across linked instruments | `strategy/tests/test_market_view_at.py` — a later underlying bar is never visible; a bar at exactly `ts` is; unknown instrument absent, not `None`; naive/aware raises |

T2's first half needed no work: `Instrument.underlying` already returns
`instrument_id.underlying` (`domain/src/tradex_domain/instruments.py`), and `Future.of` /
`Option.of` already mint the contract ids. T2 therefore *used* that shape rather than
re-inventing it.

## Design decisions (and why)

1. **The partition symbol is the full `InstrumentId`** (`NFO:NIFTY:20260604:25000:CE`). Two
   contracts on one underlying expire on different days and one strike is not another, so
   filing derivative bars under the underlying's symbol would mix them. The string is unique
   per contract and path-safe by construction — `validate_path_symbol` already runs in
   `InstrumentId.__post_init__`, so no new traversal defence is invented.
2. **Writes stay on the one path.** `write_derivatives` calls `LakeWriter.upsert`, so the lake
   lock and `CONFLICT_REJECT` apply exactly as on the equity path (W1B's single-writer rule).
3. **No expiry filter, anywhere.** An expired contract is written like a live one — it is the
   normal case for a chain that outlives its contracts. Filtering it out at the write site
   would make the one thing the task exists for impossible.
4. **No new session mask.** NSE F&O trades the same 09:15–15:30 session, so
   `market_session_mask` is reused as-is. A per-exchange mask is a real future need
   (`parquet_storage.market_session_mask`'s own comment says so) but it is not this lane's.
5. **`MarketView.at()` enforces causality rather than documenting it.** It returns the last
   bar with `timestamp <= ts` per instrument by binary search and returns nothing for an
   instrument with no such bar — "no bar yet" is not "a bar whose value is unknown", and a
   strategy that confused them would read an unwarmed series as zero. Bar series are
   snapshotted at construction, so an append during a run cannot change what an earlier
   `at()` meant.

## File list (registered in `manifest.py`)

- `market_data/src/tradex_market_data/derivatives.py` — create (`contract_kind`,
  `contract_symbol`, `derivative_frame`, `write_derivatives`, `read_derivatives`)
- `market_data/tests/test_derivatives.py` — create (8 tests)
- `strategy/src/tradex_strategy/core/views.py` — modify (`MarketView(bars=…)`, `at`, `bar_at`)
- `strategy/tests/test_market_view_at.py` — create (10 tests)
- `scripts/check_derivative_coverage.py` — create (T1's read-only check)

## T1 findings — what each broker serves, measured not assumed

Run against Dhan on 2026-12-12 (read-only, live credentials from `.env.local`):

```
index future (NFO)          NFO:NIFTY:20260702:FUT           -> InstrumentNotFoundError: no provider key
index option 25000 CE       NFO:NIFTY:20260702:25000:CE      -> InstrumentNotFoundError: no provider key
stock future (NFO)          NFO:RELIANCE:20260702:FUT        -> InstrumentNotFoundError: no provider key
stock option 1400 CE        NFO:RELIANCE:20260702:1400:CE    -> InstrumentNotFoundError: no provider key
```

**Finding 1 — the check failed for the right reason, and it is a finding in itself.** Every
contract was refused at *resolution*, not at fetch: a contract id minted from a guessed expiry
and strike is not in the master, so there is no provider key for it and no request was made.
This is the same class of mistake the equity lake paid weeks for (see CLAUDE.md's contested
symbols): an unresolved id and an empty series look identical downstream, and only the error
type tells them apart. **A derivative coverage measurement must take its contract ids from the
broker's master, never from a constructed expiry/strike pair.**

**Finding 2 — the registry has no enumeration API.** `InstrumentRegistry` exposes
`provider_key`, `resolve` and `meta`; it does not expose the set of registered instruments, and
neither does `BaseBroker`. So "list the contracts this master knows for NIFTY near this date"
cannot be asked through a public seam today — it needs the master file itself, or a new
read-only listing method. **That method is the first thing wave 6 needs**, and it is not a
W6A number: it changes a domain/brokers surface this lane does not own, so it is recorded here
rather than added by a derivatives module.

**What is claimed, and what is not.** The storage and read path are implemented and tested
(T2/T3, 18 tests). **No derivative history from any broker is claimed**: the measurement was
attempted and blocked at resolution, and the owner's first wave-6 action is
`python scripts/check_derivative_coverage.py --broker dhan --day <a real trading day>` once the
contract ids come from the master.

## Gates

- `python manifest.py --check` — no two owners of a file in one wave.
- `market_data/tests strategy/tests` — green (787 passed at hand-off).
- `ruff_ratchet` 110, `mypy_ratchet` 101, `lint-imports` 14 kept / 0 broken — unchanged.
- No shim: nothing outside `market_data`/`strategy` imported the names added here, so there is
  no old path to re-export.
