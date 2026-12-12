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

**Run 1 (2026-12-12, before the listing seam) — blocked at resolution.** Contracts were minted from a
guessed expiry and strike:

```
index future (NFO)          NFO:NIFTY:20260702:FUT           -> InstrumentNotFoundError: no provider key
index option 25000 CE       NFO:NIFTY:20260702:25000:CE      -> InstrumentNotFoundError: no provider key
stock future (NFO)          NFO:RELIANCE:20260702:FUT        -> InstrumentNotFoundError: no provider key
stock option 1400 CE        NFO:RELIANCE:20260702:1400:CE    -> InstrumentNotFoundError: no provider key
```

**Run 2 (2026-12-12, after the seam) — Dhan serves all four.** `InstrumentRegistry.instruments()`
(`domain/src/tradex_domain/wire.py`) lists what the loaded master knows, and the probe now takes its
contract ids from that list instead of inventing them. Against Dhan on `--day 2026-12-11`:

```
master carries 87926 NFO contracts, expiries 2026-12-15 .. 2036-11-27
index future (NFO)     NFO:NIFTY:20261229:FUT     -> 376 bars
index option CE (NFO)  NFO:NIFTY:20261215:25600:CE -> 376 bars
stock future (NFO)     NFO:RELIANCE:20261229:FUT  -> 376 bars
stock option CE (NFO)  NFO:RELIANCE:20261229:1340:CE -> 376 bars
```

So **Dhan does serve one-minute derivative history** for index and stock futures and options, on the
same `/charts/intraday` path as equities.

**Finding 1 — the first check failed for the right reason, and it is a finding in itself.** Every
contract was refused at *resolution*, not at fetch: a contract id minted from a guessed expiry
and strike is not in the master, so there is no provider key for it and no request was made.
This is the same class of mistake the equity lake paid weeks for (see CLAUDE.md's contested
symbols): an unresolved id and an empty series look identical downstream, and only the error
type tells them apart. **A derivative coverage measurement must take its contract ids from the
broker's master, never from a constructed expiry/strike pair.**

**Finding 2 — the registry had no enumeration API, and that was the real blocker.**
`InstrumentRegistry` exposed `provider_key`, `resolve` and `meta`; it did not expose the set of
registered instruments, and neither did `BaseBroker` (`broker.registry` was already reachable).
The seam is now `InstrumentRegistry.instruments()`, a read-only listing ordered by `str(id)`. It
is a listing, not a search: it answers "what does this master know", which is the question a
coverage probe needs.

**Finding 3 — the master is live-only, so old days cannot be probed from it.** Earliest listed
NFO expiry was 2026-12-15, so a June probe against a December contract returns `0 bars` for a
reason that has nothing to do with venue history. The script now refuses a `--day` older than the
earliest listed expiry minus `CONTRACT_HORIZON_DAYS` (100) and says so, rather than printing a
bare zero.

**What is claimed, and what is not.** The storage and read path are implemented and tested
(T2/T3, 18 tests), and **Dhan's serving of live-contract 1m history is measured** (run 2 above).
What is still not claimed: **expired-contract history**. The live master carries no expired
contracts, so that question needs another master source; `--day` inside the listed horizon is the
boundary of this probe.

## Gates

- `python manifest.py --check` — no two owners of a file in one wave.
- `market_data/tests strategy/tests` — green (787 passed at hand-off).
- `ruff_ratchet` 110, `mypy_ratchet` 101, `lint-imports` 14 kept / 0 broken — unchanged.
- No shim: nothing outside `market_data`/`strategy` imported the names added here, so there is
  no old path to re-export.
