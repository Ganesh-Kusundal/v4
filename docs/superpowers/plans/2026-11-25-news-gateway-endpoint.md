# News Gateway Endpoint Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Expose Upstox news through the gateway as `GET /v1/news`, keyed by canonical instrument ids, with each story returned once.

**Architecture:** Broker layer already maps canonical `Instrument` to the Upstox key and back (`UpstoxBroker.get_news(instruments=...)` adds `instrument_id` to each item; done, uncommitted). The gateway adds a `NewsService` shaped like `ExpiredService` (resolve via directory, call through `MarketDataRouter` under a new `news` capability, so cooldown/failover/error mapping come free). Dedup by `article_link` happens in the service, not the broker, so the broker stays a faithful pass-through.

**Tech Stack:** Python 3.13, FastAPI, pytest. Venv: `.venv/bin/python`.

**Spec:** conversation of 2026-11-25 (no spec doc). Findings it rests on: Upstox `/news` returns `{instrument_key: [items]}`; the same article is returned under every tagged stock; items have only `heading, summary, article_link, thumbnail, published_time` (epoch ms); max 30 keys per call; Dhan has no news (`supports_news=False`).

## Global Constraints

- Canonical ids on the wire (`NSE:TCS`), never Upstox keys or ISINs (gateway rule: provider internals do not reach the wire; see `router.py` canonical-message comments).
- Max 30 instruments per request (Upstox limit); more is a 400, not a silent truncation.
- Brokers without news raise `CapabilityNotSupportedError`; the router already turns that into `CapabilityUnsupported`.
- The sandbox blocks `.env.local`; live checks run unsandboxed and read-only.
- Do not touch the pre-existing uncommitted edits in `gateway/src/tradex_gateway/{directory,market}.py`, their tests, `upstox/adapter.py`'s option-chain hunk, or `trading/tests/strategy/test_pending_durability.py`. Stage by hunk/path.

## Review Focus

- Same article tagged to 3 requested symbols returns once, listing all 3 in `instruments` (Task 2).
- An unregistered/unknown symbol returns 404 `InstrumentNotFound`, not 500 (Task 2).
- 31 instruments returns 400 (Task 2).
- Broker with no news (Dhan only configured) returns the capability-unsupported error, not an empty 200 (Task 3).
- An item whose key is not in the registry (no `instrument_id`) is kept and attributed to no instrument, not crashed on (Task 2).

---

### Task 1: Pin the client and adapter change, commit it

**Files:**
- Modify: `brokers/tests/test_upstox_client.py` (class `TestNewsExtras`, ~line 666)
- Already changed, uncommitted: `brokers/src/tradex_brokers/upstox/_marketdata.py`, `brokers/src/tradex_brokers/upstox/adapter.py`, `brokers/tests/test_upstox_adapter.py`

**Interfaces:**
- Produces: `UpstoxClient.get_news(...)` items carry `instrument_key: str`; `UpstoxBroker.get_news(category="instrument_keys", instrument_keys=None, page_number=None, page_size=None, instruments=None) -> list[dict]` where items may carry `instrument_id: InstrumentId`.

- [ ] **Step 1: Add `test_get_news_keeps_instrument_key`** to `TestNewsExtras`: response `{"data": {"NSE_EQ|INE002A01018": [{"heading": "a"}], "NSE_EQ|INE467B01029": [{"heading": "b"}]}}`, call with both keys; assert `{r["instrument_key"] for r in result} == {"NSE_EQ|INE002A01018", "NSE_EQ|INE467B01029"}` and the list-envelope case (`{"data": [{"heading": "x"}]}`) yields an item with no `instrument_key`.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest brokers/tests -q`. Expected: all pass (1040+).
- [ ] **Step 3: Commit only the four broker files**: `git add brokers/src/tradex_brokers/upstox/_marketdata.py brokers/tests/test_upstox_client.py brokers/tests/test_upstox_adapter.py` plus `git add -p brokers/src/tradex_brokers/upstox/adapter.py` selecting only the `get_news` hunk (leave the option-chain hunk unstaged). Message: `feat(upstox): map news items to canonical instruments`.

### Task 2: `NewsService`

**Files:**
- Create: `gateway/src/tradex_gateway/news.py`
- Modify: `gateway/src/tradex_gateway/brokers.py:17` (add `"news"` to `CAPABILITIES`)
- Test: `gateway/tests/test_news.py`

**Interfaces:**
- Consumes: `InstrumentDirectory.resolve(text) -> ResolvedInstrument` (`.instrument`, `.instrument_id`); `MarketDataRouter.call(capability, fn, *, preferred=None) -> (result, broker_name)`; `BadRequest` from `tradex_gateway.errors`.
- Produces: `NewsService(directory, router)` with `news(self, instruments: list[str], broker: str | None = None, page_size: int | None = None) -> dict` returning `{"items": [{"heading","summary","article_link","thumbnail","published_time","instruments": [str,...]}], "broker": str}`, newest `published_time` first, one entry per `article_link`.

- [ ] **Step 1: Write failing tests** in `gateway/tests/test_news.py` using the fake-runtime helpers in `gateway/tests/gateway_support.py` (read it first; mirror how `test_market.py` builds a `QuoteService`). Tests, with exact assertions:
  - `test_same_article_returned_once_with_all_instruments`: broker fake returns the same `article_link` for `NSE:TCS` and `NSE:HDFCBANK`; assert `len(items) == 1` and `set(items[0]["instruments"]) == {"NSE:TCS", "NSE:HDFCBANK"}`.
  - `test_sorted_newest_first`: two articles, assert `published_time` descending.
  - `test_item_without_instrument_id_is_kept`: item lacking `instrument_id`; assert present with `instruments == []`.
  - `test_more_than_30_instruments_is_bad_request`: 31 ids raises `BadRequest`.
  - `test_empty_instruments_is_bad_request`.
  - `test_unknown_instrument_maps_to_not_found`: fake raises `InstrumentNotFoundError`; assert `InstrumentNotFound` raised.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest gateway/tests/test_news.py -q`. Expected: FAIL (module missing).
- [ ] **Step 3: Implement `NewsService`** in `gateway/src/tradex_gateway/news.py`, copying the `ExpiredService` shape (`expired.py:69-105`): resolve each id via the directory, call `self._router.call("news", fn, preferred=broker)` where `fn(adapter)` does `getattr(adapter, "get_news", None)`, raises `CapabilityNotSupportedError` if absent, else `adapter.get_news(instruments=[r.instrument for r in resolved], page_size=page_size)`. Group by `article_link` into a dict, collecting `str(item["instrument_id"])` into a set per article; sort by `published_time` desc. Strip `instrument_key`, `instrument_id` from the wire item.
- [ ] **Step 4: Add `"news"` to `CAPABILITIES`** in `brokers.py` (health tracks per-capability; without it `health.available("news", ...)` has no state; read `brokers.py:40-50` to confirm it is a KeyError there before assuming).
- [ ] **Step 5: Run** the new tests plus `gateway/tests/test_brokers.py`, `test_router.py`. Expected: PASS.
- [ ] **Step 6: Commit** `feat(gateway): NewsService with per-article dedup`.

### Task 3: Route and wiring

**Files:**
- Create: `gateway/src/tradex_gateway/routes/news.py`
- Modify: `gateway/src/tradex_gateway/routes/__init__.py` (import + `__all__`), `gateway/src/tradex_gateway/app.py` (~lines 176-207: `include_router(news.router)`, `app.state.news = NewsService(directory, router)`)
- Test: `gateway/tests/test_api.py` (follow its existing client fixture)

**Interfaces:**
- Consumes: `NewsService.news`; `request.app.state.run(fn, *args)` as used in `routes/expired.py`.
- Produces: `GET /v1/news?instruments=NSE:TCS,NSE:HDFCBANK&broker=&page_size=` returning the `NewsService.news` dict.

- [ ] **Step 1: Failing API tests**: `test_news_route_returns_deduped_items` (fake broker with `get_news`), `test_news_missing_instruments_is_400`, `test_news_unsupported_broker_returns_capability_error` (fake broker without `get_news`; assert the status/envelope of `CapabilityUnsupported`, check `errors.py` for the code).
- [ ] **Step 2: Run, expect FAIL** (404 route).
- [ ] **Step 3: Implement** the route: split `instruments` on commas, strip blanks, `return await request.app.state.run(request.app.state.news.news, ids, broker, page_size)`. Auth is applied app-wide (check `auth.py` is not per-route before assuming).
- [ ] **Step 4: Run** `.venv/bin/python -m pytest gateway/tests -q`. Expected: all pass except nothing new failing; compare against a pre-change run, since the working tree already carries unrelated gateway edits.
- [ ] **Step 5: Commit** `feat(gateway): GET /v1/news`.

### Task 4: Live smoke (read-only, unsandboxed)

- [ ] **Step 1:** Start the gateway the repo's usual way (`python -m tradex_gateway`, see `cli.py`) and `curl -s "localhost:<port>/v1/news?instruments=NSE:TCS,NSE:HDFCBANK"` with the API key header if `auth.py` requires one.
- [ ] **Step 2:** Expect 200, each `article_link` once, `instruments` containing canonical ids, no `NSE_EQ|` strings anywhere in the body (`grep -c "NSE_EQ|"` returns 0).
- [ ] **Step 3:** Same call with only Dhan enabled (or `broker=dhan`) returns the capability error, not an empty 200.

## Out of scope (named so nobody assumes it)

- A company-specific news source: Upstox tags market-wide stories to large caps; fixing that needs another provider.
- Polling, storage or push of news (`/ws/stream`); this is request/response only.
- Dhan news (the venue has none).

## Self-review notes

- Coverage: canonical mapping (Task 1, done), dedup (Task 2), infra capability registration and failover (Tasks 2-3), wire exposure (Task 3), live proof (Task 4).
- `primary_for("news")` falls back to `brokers[0]` (`config.py:138-146`); fine for now, no config field added.
- Unverified in this plan: `gateway_support.py` fake-broker API, `auth.py` scope, `errors.py` code for capability-unsupported. Steps say to read them first.
