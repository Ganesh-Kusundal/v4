# Fundamentals & Reference-Data Layer (`/v1/fundamentals`) — Design

**Date:** 2026-11-26
**Status:** Draft (design agreed in brainstorming; pending spec review)
**Consumer:** gateway HTTP clients (vibe-trading UI, the institutional scalper app, any v4 UI) — read-only, like `/v1/history`
**Parent pattern:** [`2026-11-06-broker-data-gateway-design.md`](./2026-11-06-broker-data-gateway-design.md) — this layer lives inside the same `tradex_gateway` data-plane and reuses its router, cache, auth, and error envelope.

---

## 1. Problem

`vibe-trading`'s UI needs per-instrument **fundamentals** — free float, shares
outstanding, face value, sector/industry, and **market cap** — for its screener,
options sizing, risk checks, and display widgets. v4 has **no fundamentals
source today**:

- `brokers/` (Dhan / Upstox / Paper) expose **zero** fundamentals/float. A grep
  of `brokers/src` for `fundamental|capital_structure|shareholding|shares_outstanding|free_float|corporate` returns only `float()` casts and the `opt_float()` option-leg helper. The capability model (`brokers/src/tradex_brokers/common/capabilities.py`) has **no `fundamentals` flag**.
- DhanHQ v2's API groups (Orders / Portfolio / EDIS / Funds / Statements / Market-quote / Option-chain / Historical / Live-feed / Security-master) carry **no** fundamentals/float; its security-master CSV gives lot/tick/expiry only.
- **Root cause:** free float is **NSE/BSE shareholding-pattern** data (promoter / FII / DII / public %), not a broker order-routing API field. So "source it from the broker" is structurally wrong for the field the consumer wants.

Empirically verified live against Yahoo on 2026-11-26:

| Field | RELIANCE.NS | TCS.NS | ITC.NS | AAPL |
|---|---|---|---|---|
| `floatShares` | 6,637,879,195 ✅ | 1,019,251,435 ✅ | 9,675,459,060 ✅ | 14,507,477,291 ✅ |
| `sharesOutstanding` | null ❌ | null ❌ | 12,532,697,881 ✅ | populated ✅ |
| `marketCap` | null ❌ | null ❌ | populated ✅ | populated ✅ |

→ **Yahoo float is reliable for Indian names; `sharesOutstanding`/`marketCap` are not.** This drives two decisions below (provider abstraction, derive market-cap rather than store it).

## 2. Decisions (locked)

| Decision | Choice |
|---|---|
| Scope | **Both, phased.** Phase 1 = reference fields (this spec). Phase 2 = financial statements/ratios, deferred but contract-ready. |
| Source | **Pluggable `FundamentalsProvider`** (a `tradex_domain` Protocol). Seed with **Yahoo** (float, sector) + **NSE shareholding** (authoritative shares/float). Broker is **not** a fundamentals source. |
| Market cap | **Never stored.** Derived at read time = `shares_outstanding (store) × LTP (gateway MarketDataRouter)`. Free-float `market value` likewise. |
| Storage | `market_data/` → new `FundamentalsStore`: a standalone small-parquet store keyed by `instrument_id` (atomic writes like `ParquetStorage._write_atomic`); it does **not** reuse `ParquetStorage.upsert`, which is OHLCV-partition-specific. |
| Surface | `gateway/` → new `FundamentalsService` + `routes/fundamentals.py`, reusing `NewsService`'s structure. |
| New package | **None.** Reuse `domain` + `market_data` + `gateway`. Providers live in `market_data` (the ingest layer). |
| Markets | **India only** (NSE/BSE canonical ids). |
| Mutability | Frozen dataclasses; `Decimal` for money/face-value; integer counts for share numbers. Capability-loud on missing fields. |

## 3. Architecture

```
gateway client ──REST/WS──▶ tradex_gateway
                            FundamentalsService
                              ├─ InstrumentDirectory      canonical id resolution (reused)
                              ├─ FundamentalsStore (mkt_data)   parquet, store-first read
                              │     (standalone parquet, not ParquetStorage.upsert)
                              ├─ FundamentalsProvider (domain Protocol)
                              │     ├─ YahooFundamentalsProvider   float, sector, industry   (mkt_data)
                              │     └─ NSEFundamentalsProvider     shares_outstanding, float  (mkt_data)
                              ├─ MarketDataRouter         LTP for derived market_cap (reused)
                              └─ cache (TTL) + single-flight (reused)

scheduled backfill: scripts/sync_fundamentals.py  ──▶ FundamentalsStore   (compose cron, optional)
```

- **Read path is store-first**: hit → serve (`cached=true`); miss/stale → run provider (single-flight), upsert, serve, mark `degraded` if a provider failed but a partial snapshot exists.
- **Derivation in the gateway**, not the provider: `market_cap.value = shares_outstanding × LTP.ltp`, with `as_of_price_ts` carried alongside so consumers know the price and the share count have different refresh cadences.

## 4. Package layout & import boundaries

```
domain/src/tradex_domain/fundamentals.py        FundamentalsSnapshot (frozen), FundamentalsProvider (Protocol)
market_data/src/tradex_market_data/fundamentals/
  store.py                                       FundamentalsStore (standalone parquet, not ParquetStorage.upsert)
  providers/__init__.py                          registry / auto-selection
  providers/yahoo.py                             YahooFundamentalsProvider (quoteSummary defaultKeyStatistics)
  providers/nse.py                               NSEFundamentalsProvider (shareholding / capital structure)
  sync.py                                        SyncFundamentalsService (mirrors sync_service/universe_sync)
gateway/src/tradex_gateway/fundamentals.py       FundamentalsService
gateway/src/tradex_gateway/routes/fundamentals.py  GET + batch routes (mirrors routes/news.py)
scripts/sync_fundamentals.py                     backfill entry point
```

Root changes:

- **No new workspace member.**
- `tests/test_import_boundaries.py` `_ALLOWED`: permit `tradex_market_data → tradex_domain` (already allowed) and the provider HTTP usage staying inside `market_data`.
- Import-linter: the existing `gateway layer` contract (forbidding `tradex_interfaces`/`execution`/`strategy`/`replay`/`application`/`duck_analytics`) is **unchanged**; gateway still imports only `domain`, `brokers`, `config`, `market_data`, `runtime`, `observability`.
- `domain` gains **no** new dependencies — the Protocol references only its own types.

## 5. External contract (`/v1`, `X-API-Key` — inherited from gateway)

| Method + path | Request | Response |
|---|---|---|
| `GET /v1/fundamentals/{instrument_id}?fields=&source=auto\|yahoo\|nse` | canonical id (`NSE:RELIANCE`) | snapshot + derived, see shape below |
| `POST /v1/fundamentals/batch` | `{instruments:[...] ≤ 100, source?}` | per-item snapshot **or** `{error}` (partial-failure like `/v1/history/batch`) |

Per-instrument response:

```json
{
  "instrument": "NSE:RELIANCE",
  "as_of": "2026-11-26",
  "source": "yahoo+nse",
  "fields": {
    "float_shares": 6637879195,
    "shares_outstanding": 6770988900,
    "face_value": "10.00",
    "sector": "Energy",
    "industry": "Oil & Gas Refining & Marketing",
    "isin": "INE002A01018"
  },
  "derived": {
    "market_cap": {"value": "8825000000000.00", "currency": "INR", "as_of_price_ts": 1795600749000, "ltp": "1303.00"},
    "free_float_pct": 97.99
  },
  "coverage": {"requested": ["float_shares","shares_outstanding","face_value","sector","market_cap"], "returned": [...], "complete": true},
  "degraded": false,
  "cached": true
}
```

Semantics (match `/v1/history`):

- Money → `Decimal`-serialized strings; share counts → integer; prices/`ts` → epoch **milliseconds UTC**; `as_of` → ISO date (the fundamental's effective date, distinct from the price `as_of_price_ts`).
- `source=auto` merges providers (Yahoo float/sector, NSE shares/float); a field present from both → prefer NSE (authoritative).
- Missing field → **omitted** from `fields` and listed as **not returned** in `coverage`; never `0`. An instrument the provider has no record for → `instrument_not_found` (404). A provider that is down but a stale snapshot exists → `degraded=true`, `coverage.complete=false`.
- Batch: only the failing item carries `{"error":{...}}`; siblings succeed with HTTP 200.
- `fields` lets a client request a subset (default = all Phase-1 fields).

## 6. Provider abstraction & error mapping

`domain` Protocol:

```python
@dataclass(frozen=True)
class FundamentalsSnapshot:
    instrument_id: InstrumentId
    as_of: date
    source: str
    float_shares: int | None
    shares_outstanding: int | None
    face_value: Decimal | None
    sector: str | None
    industry: str | None
    isin: str | None

class FundamentalsProvider(Protocol):
    name: str
    def supports(self, capability: str) -> bool: ...
    def fetch(self, ids: Sequence[InstrumentId]) -> list[FundamentalsSnapshot]: ...
```

- **`YahooFundamentalsProvider`** — `quoteSummary` modules `defaultKeyStatistics`, `summaryProfile`, `summaryDetail`; cookie+crumb handshake **encapsulated inside the provider** (verified recipe: `GET fc.yahoo.com` → `/v1/test/getcrumb` → `/v10/finance/quoteSummary/{sym}?modules=…&crumb=…`, browser UA). Maps canonical `NSE:RELIANCE` → `RELIANCE.NS`. Exposes `float_shares`, `sector`, `industry`; **does not** claim `shares_outstanding` for India (known-null).
- **`NSEFundamentalsProvider`** — shareholding pattern / capital structure → `shares_outstanding`, `float_shares`, `face_value`, `isin`. Fragile (anti-bot) → behind the same adapter resilience; never a hot-path dependency (driven by scheduled sync).
- Both raise typed `SDKError`/`CapabilityNotSupportedError` for unsupported fields; the service maps to gateway codes.
- Outbound calls reuse the broker rate/retry patterns (`brokers/common/resilience.py` style) — no bespoke limiter.

## 7. Storage & refresh

- Parquet table `fundamentals`, columns `[instrument_id, effective_as_of, source, float_shares, shares_outstanding, face_value, sector, industry, isin]`, atomic upsert via `FundamentalsStore.upsert` (own parquet file) keyed on `instrument_id`, latest `effective_as_of` wins. `raw_json` preserves provider payload for Phase-2 extraction without re-fetch; it is **not** persisted in Phase 1 — `FundamentalsSnapshot` carries no such field, so the file holds the nine typed columns and `raw_json` arrives with Phase 2.
- **Read store-first**; on miss or older than `FUND_STALE_AFTER_DAYS` (default 7 for reference fields) → provider fetch + upsert (single-flight keyed by instrument set).
- **Scheduled backfill** `scripts/sync_fundamentals.py` refreshes the active universe quarterly and on detected corporate actions (reuse `CorporateActionStore` triggers). Optional service in `deploy/compose.yml` (cron-style, not part of the request path).
- Gateway TTL cache for fundamentals is longer than quotes (default 3600 s) — reference data changes slowly; `?refresh=1` bypasses.

## 8. Authentication and configuration (env, `.env.local` via `tradex_config.env.load_env_file`)

| Variable | Default | Meaning |
|---|---|---|
| `FUND_PROVIDER` | `auto` | `auto`/`yahoo`/`nse` selection |
| `FUND_YAHOO_ENABLED` | `true` | toggle Yahoo provider |
| `FUND_NSE_ENABLED` | `true` | toggle NSE provider |
| `FUND_STALE_AFTER_DAYS` | `7` | store-first staleness window |
| `FUND_CACHE_TTL_SECONDS` | `3600` | gateway response TTL |
| `FUND_STORE_DIR` | datalake default | parquet location |
| `FUND_BATCH_MAX` | `100` | batch instruments cap |

Auth: **no new auth** — the gateway `X-API-Key` dependency already wraps all `/v1/*`; adding a route inherits it automatically.

## 9. Errors and observability

Reuse the gateway envelope `{"error":{"code","message","retryable","retry_after"}}`. New/related codes: `instrument_not_found` 404, `unsupported_field` 422, `provider_rate_limited` 429/503, `fundamentals_unavailable` 503 (both providers down, no stale). Metrics (`/metrics`): provider hit/miss/latency by source, stale-backfill count, `degraded` rate, cache hit ratio. Structured logs carry request id; never log provider tokens/cookies.

## 10. Testing

- **Unit:** snapshot validation (Decimal/int), market-cap & free-float derivation math, provider symbol mapping (`NSE:RELIANCE`↔`RELIANCE.NS`), error→code mapping, staleness/single-flight.
- **Contract:** FastAPI `TestClient` with a **fake provider** — response shape, `coverage`/`degraded`/`cached`, auth refusal (401), batch partial-failure, unknown instrument (404).
- **Store:** parquet round-trip + atomic upsert + latest-`effective_as_of` selection.
- **Integration (opt-in, `-m live`, excluded from CI):** one NSE equity end-to-end (Yahoo float + NSE shares + derived mcap vs broker LTP).
- **Existing gates:** import-linter, `tests/test_import_boundaries.py`, ruff, mypy, coverage `fail_under=80`.

## 11. Delivery slices

1. **Contract:** `domain` `FundamentalsSnapshot` + `FundamentalsProvider` + errors; `market_data` `FundamentalsStore` (+ store tests with a fake provider).
2. **Providers:** Yahoo (float/sector, crumb encapsulated) then NSE (shares/float); `FUND_PROVIDER` config; resilience wiring.
3. **Gateway surface:** `FundamentalsService` (store-first, single-flight, derive mcap via `MarketDataRouter`) + `routes/fundamentals.py` (GET + batch); cache/auth metrics.
4. **Ingest:** `SyncFundamentalsService` + `scripts/sync_fundamentals.py` + optional `compose.yml` service; observability counters.
5. **Hardening:** coverage to 80%, error-code parity review, `-m live` smoke, docs.

## 12. Out of scope (this slice)

- Financial statements / ratios / earnings calendars (**Phase 2** — additive modules on the same Protocol + a `financials` parquet dataset; `raw_json` (added with Phase 2) future-proofs extraction).
- Non-Indian markets; historical fundamentals **time-series** (point-in-time is Phase 2).
- Any change to vibe-trading code (per the agreed "backfill v4-native only" end-state).
- Persisting point-in-time shareholding restatements.

## 13. Risks & open questions

- **Yahoo ToS / crumb fragility** — unofficial; mitigate by keeping it out of the hot path (store-first, scheduled sync) and behind the provider abstraction so it can be swapped for NSE/vendor without contract change.
- **NSE scraping fragility / anti-bot** — same mitigation; quarterly cadence keeps request volume tiny.
- **Float definition drift** — Yahoo `floatShares` ≠ NSE "free float" exactly (minimum-scalar / promoter-adjustment rules). NSE is authoritative; `auto` prefers it. Document the difference; expose `source` per field via `coverage`.
- **`market_cap` accuracy** hinges on `shares_outstanding`, which is Yahoo-null for many IN names → NSE-sourced; flag as `degraded` if only Yahoo float is available and shares are stale.
- **Phase-2 provider keys** — decide now whether statements come from the same providers or a paid vendor (record as an ADR in Phase 2).
