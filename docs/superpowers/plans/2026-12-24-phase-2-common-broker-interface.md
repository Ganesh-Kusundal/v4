# Phase 2, Common Broker Interface: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The gateway finds the right instrument every time, and a broker error looks like an error, never like an empty result or a price of 0.

**Architecture:** The interface already exists (`BrokerAdapter` and the stream ports in `domain/src/tradex_domain/protocols.py`); no second one is built. Every Dhan lookup takes (segment, security id), and the two places that register a bare id are removed. Every read passes its response through the check the market data calls already use. Broker limits move into the existing capabilities record. One contract suite holds Dhan, Upstox and Paper to the same rules.

**Tech Stack:** Python 3.13, FastAPI, pytest (gateway). No new dependencies.

**Spec:** `docs/architecture-review/2026-12-23-trading-platform-architecture-review.md`, section 7 and section 14 phase 2 (line 864), with section 15 for the tests.

## Decisions to check

1. **This plan and the workspace plan cannot run at the same time.** `2026-12-24-trading-workspace-release-1.md` is being worked on now in this same folder, on `feat/trading-workspace-r1`. The files do not overlap, but one folder holds one branch. Phase 2 starts when that work is paused or finished.
2. **Dhan positions and holdings are fixed too.** The review did not list this. Dhan sends `costPrice` for positions and `totalQty` for holdings; our code reads neither, so the average price of every position and the quantity of every holding is 0. It is the same function the id fix changes.
3. **A holding marked `ALL` is looked up on NSE, then BSE.** Dhan uses `ALL` when a share trades on both. No cash id is used by both exchanges in the 24 December master, so the order cannot pick a wrong share.
4. **An order row with an unknown id is skipped and logged.** The rest of the order book loads. That one order is missing from the list the app sees, and the log names it. Reading, changing or cancelling that single order still raises, as today.
5. **A live frame whose segment and id match nothing is dropped and logged once.** Today such a frame falls back to the bare id and is delivered as another instrument. NSE commodity contracts (`NSE_COMM`) have no documented feed code, so frames for them stop here instead of being guessed.
6. **A quote without a row or a price raises `InstrumentNotFoundError`.** The router then asks the next broker, and the paper broker already behaves this way. A price of 0 that the broker really sent is kept.
7. **No new `missing` list on the wire.** The review asks for one; `/api/v1` already returns `errors[instrument]` for each missing quote.
8. **Unpriced chains are marked in the `/api/v1` answer only.** The older typed route needs changes to `schema.json` and `api.ts`, which the workspace plan is editing.
9. **An Upstox MCX chain raises when the caller refuses the master list.** The router then asks Dhan, which has MCX chains.
10. **Error checks also cover order and account reads.** The review names the Upstox chain and expired-contract calls. The Dhan and Upstox order, position, holding and account reads have the same fault: a 429 becomes "no orders".
11. **Dhan error `DH-1111` means "no holdings".** Only a third-party client documents it. Without this rule the new check could turn an empty account into an error.
12. **Limits stay where one reader already owns them.** Option chain pacing stays in `common/rate_table.py`: at one request per 3 seconds the "10 names per 8 seconds" limit cannot be reached. Phase 3 reads the new connection and depth fields.
13. **The existing contract suite is extended.** `brokers/tests/contract/test_broker_contract_suite.py` already runs all three brokers against recorded answers, so no second file is made.
14. **Dhan order updates over the socket are not fixed here.** The documented message (`{"Data": {...}, "Type": "order_alert"}`) matches nothing in our reader and is dropped silently. The fix can only be proven with a live order. It must be done before live Dhan orders; paper is not affected.

**Out of scope:** the other rows of section 9.2 (bare names such as `CRUDEOIL`, index fallback ids, Upstox tick size, expired-contract filtering: phase 5), socket counting and splitting depth at 50 (phase 3), order calls blocked by depth reconnects or 429s (phases 3 and 6).

## Global Constraints

- Write a failing test first. One concern per commit. Run the package's existing tests before moving on.
- Wire changes only add fields.
- Run every v4 test through `suites.sh` (below). It tests a copy of the working tree without `.env*`. A git worktree would test the main checkout's code instead of its own.
- No full test runs between 09:15 and 15:30 IST on a trading day. They slow the live feed on this Mac. Single test files are fine.
- Do not hardcode broker instrument tokens. Do not swallow exceptions silently.
- `except Exception`, `except BaseException` and bare `except` may not increase in any package. `brokers` is exactly at its limit of 44. Catch named errors.
- Log an id, a segment and an order id when a row is skipped. Never log a token, a client id or a whole row.
- Writes (submit, change, cancel, margin, convert, exit all) keep their behaviour.
- Never push. End each commit message with `Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>`.
- Ask the user before every gateway or app restart, and restart only outside 09:15–15:30 IST.
- Rollback: revert this phase's commits and restart the gateway. No stored data changes.

## Review Focus

1. The same id for an NSE share and an NFO option in one depth message: two books come out, each with its own prices, instead of one merged book. (Task 1)
2. A holding marked `ALL` whose id also belongs to an MCX contract (590003): the BSE share is returned. (Task 2)
3. A Dhan option chain whose legs are already in the master: the chain loads without a key collision and the master keeps its entries. (Task 3)
4. A Dhan account with no holdings, answered with error `DH-1111`: an empty list, not an error. (Task 4)
5. A token refresh that keeps failing while the token is still valid, then the token really expires or the broker rejects it: requests work until then, and raise after. (Task 8)

---

## Before Task 1

- [ ] **Check the tree.** Run `git status --short | grep '^ M'`. Expected: no output. If files are listed, stop: their author must commit them first.
- [ ] **Check that no other session is editing this folder**, including the workspace plan's. Ask the user which plan goes first. Then run `git switch -c fix/phase-2-broker-interface fix/phase-1b-silent-losses`. If phase 1b has been merged by then, branch from where it was merged.
- [ ] **Save the test runner** as `$TMPDIR/suites.sh`. Copy the script from `2026-12-23-phase-1b-stop-silent-losses.md` ("Save the test runner") and replace its `run misc …` line with these four. The 1b script leaves out the broker, domain and parity tests, which this phase changes most.

```bash
  run misc 'observability/tests config/tests' &
  run brokers brokers/tests &
  run domain 'domain/tests tests/domain' &
  run parity trading/tests/parity &
```

- [ ] **Correct two outdated tests** in `brokers/tests/common/test_ws_reconnect_flap_guard.py`. Since `896ba3c9` (18 December) a refused socket skips the flat retries, so the attempt count starts one higher. Change `attempt_count == 4` to `5` and `attempt_count == 2` to `3`. Run `bash $TMPDIR/suites.sh flap brokers/tests/common/test_ws_reconnect_flap_guard.py`; expected: 2 passed. Commit as `test(brokers): expect the refused-socket backoff in the flap guard`.
- [ ] **Record the baseline.** Outside market hours, about a minute each:

```bash
bash $TMPDIR/suites.sh base; cp $TMPDIR/suites/base/failures.txt $TMPDIR/suites/b2.txt
.venv/bin/python scripts/broad_handler_ratchet.py > $TMPDIR/suites/b2-handlers.json
.venv/bin/python scripts/ruff_ratchet.py > $TMPDIR/suites/b2-ruff.txt 2>&1
.venv/bin/python scripts/mypy_ratchet.py > $TMPDIR/suites/b2-mypy.txt 2>&1
```

"No new failures" below means: `comm -13 $TMPDIR/suites/b2.txt $TMPDIR/suites/NAME/failures.txt` prints nothing. The tree is not green today. Expect 79 failures (58 in the 1b groups, 21 parity); on 24 December there were 81, including the two tests corrected above. The broad-handler, ruff and mypy gates were already red that day. Compare with the baseline; do not expect green.

---

### Task 1: Dhan live frames resolve by segment and id

**Files:**
- Create: `brokers/tests/contract/fixtures/dhan_master_sample.csv`
- Modify: `brokers/src/tradex_brokers/dhan/depth_parser.py`, `brokers/src/tradex_brokers/dhan/ws_streams.py`, `brokers/src/tradex_brokers/common/ws_shared.py` (`cached_instrument`)
- Test: `brokers/tests/contract/test_broker_contract_suite.py`; test setup in `brokers/tests/test_dhan_tick_parser.py`, `brokers/tests/common/test_ws_reconnect_hook.py`, `brokers/tests/test_stream_reconnect_harness.py`, `brokers/tests/test_dhan_depth_repeated_side.py`, `trading/tests/parity/test_live_tape_parity.py`

**Interfaces:**
- Produces: `parse_depth_frame(...)` entries gain `"segment": int` (header byte 3). `_DhanLedgerFeedMixin._cached_instrument(self, key: str, segment: int) -> Instrument | None`, shared by the market and depth streams. Test helpers `MASTER_ROWS`, `COLLIDING_IDS`, `_master_registry()` in the contract suite.

- [ ] **Step 1: Make the master sample**

Save as `$TMPDIR/sample.py` and run `.venv/bin/python $TMPDIR/sample.py runtime/dhan-instruments-2026-12-24.json > brokers/tests/contract/fixtures/dhan_master_sample.csv`. The input is CSV despite its name. Expected: a header and 38 rows, about 4 KB. It holds ids 121601 (an ONGC option) and 132639 (a RELIANCE option), and up to three shared ids for each segment. If that day's file has been cleaned up, any later day works; the row count then differs, and 121601 and 132639 must still be present.

```python
import collections, csv, sys
rows = list(csv.reader(open(sys.argv[1], encoding="utf-8")))
head, body = rows[0], rows[1:]
by_id = collections.defaultdict(list)
for r in body:
    by_id[r[2]].append(r)
want, picked = {"121601", "132639"}, collections.Counter()
for r in body:
    seg = (r[0], r[1])
    if len({(x[0], x[1]) for x in by_id[r[2]]}) > 1 and picked[seg] < 3:
        picked[seg] += 1
        want.add(r[2])
out = csv.writer(sys.stdout, lineterminator="\n")
out.writerow(head)
out.writerows(r for r in body if r[2] in want)
```

- [ ] **Step 2: Write the failing tests** in the contract suite. New imports: `logging`, `parse_dhan_master` from `tradex_brokers.dhan.master`.

```python
MASTER_ROWS = parse_dhan_master((FIXTURES.parent / "dhan_master_sample.csv").read_bytes(), strict=False)
COLLIDING_IDS = ("121601", "132639")

def _master_registry():
    broker = DhanBroker(transport=None)
    broker.load_instruments(MASTER_ROWS)
    return broker.registry

def _depth_side(segment, security_id, code, price):  # code 41 is bid, 51 is ask
    header = struct.pack("<hBBiI", 12 + 20 * 16, code, segment, security_id, 0)
    return header + struct.pack("<dII", price, 10, 1) * 20

def _depth_backend(registry, seen):
    backend = DhanDepthStreamBackend(token_provider=lambda: "t", client_id="c", registry=registry, reconnect=False)
    backend._depth_handlers["h"] = seen.append
    return backend

@pytest.mark.parametrize("security_id", COLLIDING_IDS)
def test_dhan_depth_resolves_by_segment(security_id):
    registry, seen = _master_registry(), []
    _depth_backend(registry, seen).feed_raw(
        _depth_side(2, int(security_id), 41, 10.0) + _depth_side(2, int(security_id), 51, 10.5))
    assert [d.instrument.instrument_id for d in seen] == [registry.resolve(f"NFO:{security_id}")]

def test_dhan_depth_keeps_one_id_in_two_segments_apart():
    registry, seen = _master_registry(), []
    shared = next(r["security_id"] for r in MASTER_ROWS
                  if r["exchange"] == "NSE" and registry.resolve(f"NFO:{r['security_id']}"))
    _depth_backend(registry, seen).feed_raw(
        _depth_side(1, int(shared), 41, 10.0) + _depth_side(2, int(shared), 41, 20.0))
    assert {d.instrument.instrument_id: d.bids[0][0].value for d in seen} == {
        registry.resolve(f"NSE:{shared}"): Decimal("10"), registry.resolve(f"NFO:{shared}"): Decimal("20")}

def test_dhan_frame_with_unknown_segment_is_dropped_and_logged_once(caplog):
    registry, seen = _master_registry(), []
    backend = _depth_backend(registry, seen)
    with caplog.at_level(logging.WARNING):
        for _ in range(3):
            backend.feed_raw(_depth_side(6, 121601, 41, 10.0))
    assert seen == []
    assert [r.getMessage() for r in caplog.records if "dhan_unmapped_frame" in r.getMessage()] == [
        "dhan_unmapped_frame segment=6 security_id=121601"]
```

In `test_dhan_tick_parser.py`, beside the JSON tick test, add `test_json_tick_resolves_by_segment`: with ids `NSE:2885` and `NFO:2885` registered to two instruments, the frame `'{"ExchangeSegment": "NSE_FNO", "SecurityId": "2885", "last_price": 1300.5}'` delivers a quote for the NFO one.

- [ ] **Step 3: Run and see them fail**

Run: `bash $TMPDIR/suites.sh t1 'brokers/tests/contract/test_broker_contract_suite.py brokers/tests/test_dhan_tick_parser.py'`
Expected: the new tests fail. Depth delivers the `NSE_COMM` gold option for both ids, the shared id gives one instrument at price 20, and the unknown segment is delivered.

- [ ] **Step 4: Implement**

1. `depth_parser.py`: add `"segment": chunk[3]` to each entry.
2. `ws_shared.cached_instrument`: with a `segment`, look up only `f"{exchange}:{key}"`; no segment entry or no match returns `None`. Without a segment (Upstox passes a full key) nothing changes. Update the docstring.
3. `ws_streams.py`: move `_cached_instrument` into `_DhanLedgerFeedMixin` and delete the two copies. On `None`, log `dhan_unmapped_frame segment=%s security_id=%s` once for each pair, using a set on the instance.
4. `DhanDepthStreamBackend.feed_raw`: group packets by `(segment, security_id)`.
5. The JSON tick path (about line 425): turn the segment string into an exchange with `DHAN_SEGMENT_EXCHANGE` and resolve `f"{exchange}:{sec_id}"`. Same drop and log on a miss.

- [ ] **Step 5: Fix the test setup that relied on the bare id.** In the files listed above, register `NSE:2885` instead of `2885`. Depth frames built with segment byte 0 (that is the index segment) use 1.

- [ ] **Step 6: Run and see them pass**

Run: `bash $TMPDIR/suites.sh t1 'brokers/tests trading/tests/parity/test_live_tape_parity.py'`
Expected: no new failures.

- [ ] **Step 7: Commit** as `fix(dhan): resolve live frames by segment and security id`.

---

### Task 2: Dhan orders, positions and holdings show the right contract and size

**Files:**
- Modify: `brokers/src/tradex_brokers/dhan/client.py` (`_order_from_row`, `_positions`), `brokers/src/tradex_brokers/dhan/_orders.py` (`get_orderbook`, `get_order_list`), `brokers/src/tradex_brokers/upstox/client.py` (`_positions`), `brokers/src/tradex_brokers/upstox/_orders.py` (`get_orderbook`)
- Test: `brokers/tests/contract/test_broker_contract_suite.py`; rows in `brokers/tests/test_dhan_client.py`, `brokers/tests/contract/fixtures/recorded_cases.json`

**Interfaces:**
- Consumes: `MASTER_ROWS`, `COLLIDING_IDS`, `_master_registry()` (Task 1).
- Produces: `DhanClient._row_instrument_id(self, row: Mapping[str, Any]) -> InstrumentId | None`. Test helper `_broker(cls, body, registry=None)`.

- [ ] **Step 1: Write the failing tests** in the contract suite

```python
def _broker(cls, body, registry=None):
    fake = FakeFetch()
    fake.ordered([body if isinstance(body, dict) else {"status": "success", "data": body}])
    broker = cls.from_fetch(fetch=fake, registry=registry or _registry())
    broker.connect()
    return broker

def _order_row(security_id, segment, order_id="42"):
    return {"orderId": order_id, "securityId": security_id, "exchangeSegment": segment, "orderStatus": "PENDING",
            "transactionType": "BUY", "orderType": "MARKET", "quantity": 10, "filledQty": 0}

@pytest.mark.parametrize("security_id", COLLIDING_IDS)
def test_dhan_order_and_position_resolve_by_segment(security_id):
    registry = _master_registry()
    expected = registry.resolve(f"NFO:{security_id}")
    broker = _broker(DhanBroker, [_order_row(security_id, "NSE_FNO")], registry)
    assert [o.instrument.instrument_id for o in broker.get_orderbook()] == [expected]
    broker = _broker(DhanBroker, [{"securityId": security_id, "exchangeSegment": "NSE_FNO",
                                   "netQty": 500, "costPrice": 12.5}], registry)
    (position,) = broker.get_positions()
    assert position.instrument.instrument_id == expected
    assert (position.quantity.value, position.avg_price.value) == (Decimal("500"), Decimal("12.5"))

def test_dhan_holding_reads_total_quantity():
    broker = _broker(DhanBroker, [{"exchange": "ALL", "securityId": "2885", "totalQty": 7, "avgCostPrice": 1200.5}])
    (holding,) = broker.get_holdings()
    assert (holding.instrument.instrument_id, holding.quantity.value, holding.avg_price.value) == (
        INSTRUMENT.instrument_id, Decimal("7"), Decimal("1200.5"))

def test_dhan_holding_on_all_exchanges_is_never_a_commodity():
    registry = _master_registry()  # 590003 is a BSE share and an MCX silver option
    broker = _broker(DhanBroker, [{"exchange": "ALL", "securityId": "590003", "totalQty": 1, "avgCostPrice": 1}], registry)
    assert [h.instrument.instrument_id for h in broker.get_holdings()] == [registry.resolve("BSE:590003")]

def test_dhan_unknown_order_row_is_skipped(caplog):
    broker = _broker(DhanBroker, [_order_row("2885", "NSE_EQ"), _order_row("999999", "NSE_FNO", "43")])
    assert [o.order_id.value for o in broker.get_orderbook()] == ["42"]
    assert any(all(part in r.getMessage() for part in ("NSE_FNO", "999999", "43")) for r in caplog.records)

def test_upstox_unknown_order_row_is_skipped(caplog):
    row = {"order_id": "42", "instrument_token": "NSE_EQ|INE002A01018", "status": "open",
           "transaction_type": "BUY", "order_type": "MARKET", "quantity": 10, "filled_quantity": 0}
    broker = _broker(UpstoxBroker, [row, {**row, "order_id": "43", "instrument_token": "NSE_FO|999999"}])
    assert [o.order_id.value for o in broker.get_orderbook()] == ["42"]
    assert any("NSE_FO|999999" in r.getMessage() and "43" in r.getMessage() for r in caplog.records)
```

Also pin a closed position: a row with `"netQty": 0, "quantity": 5` gives quantity 0.

- [ ] **Step 2: Run and see them fail**

Run: `bash $TMPDIR/suites.sh t2 brokers/tests/contract/test_broker_contract_suite.py`
Expected: order and position give the gold option, the holdings list is empty or has quantity 0, and the unknown rows raise `ValueError: Dhan order missing mapped securityId` and `ValueError: Upstox order missing mapped instrument token`.

- [ ] **Step 3: Implement**

1. `_row_instrument_id`: the id is `securityId` or `security_id`. The exchange is `DHAN_SEGMENT_EXCHANGE[exchangeSegment]`; without that field use `exchange`, where `ALL` means try `NSE:` then `BSE:`. Return `None` when there is no segment or no match. There is no bare lookup.
2. `_order_from_row` uses it and still raises when it returns `None`, so single-order calls stay loud.
3. The two list reads (`get_orderbook`, `get_order_list`) skip a row that does not map and log a warning with segment, id and order id. Do the same in the Upstox `get_orderbook`. Check the mapping before building the order; do not catch `ValueError`, which would hide other faults.
4. `_positions` (Dhan): quantity is the first field present of `netQty`, `totalQty`, `quantity`. Price is the first present of `costPrice`, `avgCostPrice`, `averagePrice`. "Present" means the key exists and is not `None`, so 0 counts.
5. An unknown id in either broker's `_positions` logs a warning. Today it is skipped silently.

- [ ] **Step 4: Update the recorded rows.** Dhan always sends `exchangeSegment`; our fixtures leave it out. Add `"exchangeSegment": "NSE_EQ"` to the Dhan `partial_fill` row in `recorded_cases.json` and to the nine `securityId` rows in `test_dhan_client.py`, using the segment each row's instrument has.

- [ ] **Step 5: Run and see them pass**

Run: `bash $TMPDIR/suites.sh t2 brokers/tests`
Expected: no new failures.

- [ ] **Step 6: Commit** as `fix(brokers): map orders, positions and holdings by segment, and skip unknown rows loudly`.

---

### Task 3: A Dhan id without its segment finds nothing

**Files:**
- Create: `scripts/check_dhan_master_lookup.py`
- Modify: `brokers/src/tradex_brokers/dhan/adapter.py` (`_extra_row_aliases`, about line 228), `brokers/src/tradex_brokers/common/instrument_loader.py` (`load_mcx_rows`, line 433), `brokers/src/tradex_brokers/dhan/_marketdata.py` (`get_option_chain`, line 298), a stale comment in `brokers/src/tradex_brokers/common/base.py` (`load_instruments`)
- Test: `brokers/tests/contract/test_broker_contract_suite.py`, `brokers/tests/test_dhan_client.py`, and the setup listed in step 4

**Interfaces:**
- Consumes: `MASTER_ROWS`, `_master_registry()` (Task 1).
- Produces: `scripts/check_dhan_master_lookup.py MASTER_PATH`, exit code 1 if any row resolves wrongly (used in Task 9).

- [ ] **Step 1: Write the failing tests**

```python
def test_dhan_ids_resolve_only_with_their_segment():
    registry = _master_registry()
    for row in MASTER_ROWS:
        assert registry.resolve(f"{row['exchange']}:{row['security_id']}") == build_instrument_from_row(row).instrument_id
    assert [r["security_id"] for r in MASTER_ROWS if registry.resolve(r["security_id"]) is not None] == []
```

`build_instrument_from_row` comes from `tradex_brokers.common.instruments`.

In `test_dhan_client.py`, next to the existing chain tests, add `test_chain_legs_already_in_the_master_keep_their_entry`: register `NFO:55001` to the chain's own call contract, load the chain with a call leg of id 55001, and assert that it loads and that `registry.resolve("NFO:55001")` is unchanged and `registry.resolve("55001") is None`.

- [ ] **Step 2: Run and see them fail**

Run: `bash $TMPDIR/suites.sh t3 'brokers/tests/contract/test_broker_contract_suite.py brokers/tests/test_dhan_client.py'`
Expected: the bare-id list is not empty.

- [ ] **Step 3: Implement**

1. Delete the `_extra_row_aliases` override in `dhan/adapter.py`; the base hook does nothing.
2. Delete `if sec_id: registry.add_alias(sec_id, …)` in `load_mcx_rows`. Only tests call that function; keep the rest of it.
3. In the Dhan `get_option_chain`, register each leg under `f"{self._option_exchange(underlying)}:{id}"`, and only when `self._registry.resolve(key) is None`. `register()` raises on a key that is already taken, and the master's entry is the better one.
4. Correct the comment about bare chain ids in `BaseBroker.load_instruments`.

- [ ] **Step 4: Move the tests off bare ids**

| File | Change |
|---|---|
| `common/test_client_seam.py:23`, `test_dhan_adapter.py:57`, `test_dhan_client.py:55`, `test_history_memory_efficiency.py:22`, `test_v3_port.py:872`, `contract/test_broker_contract_suite.py:67` | Register `NSE:2885` or `IDX:13`; drop the bare alias |
| `test_v3_port.py:185–224` | Expect `load_mcx_rows` to add no bare alias |
| `test_dhan_adapter.py:814` | `"509665"` becomes `"MCX:509665"` |
| `test_dhan_adapter.py:929` | Drop the bare `"19257"` assertion, keep `NSE:19257` |
| `test_dhan_client.py:925, 983` | `"55001"`, `"55003"`, `"55004"` become `"NFO:…"` |
| `test_dhan_client.py:1013` | `"573528"`, `"573687"` become `"MCX:…"` |
| `test_dhan_tick_parser.py`, `TestBareIdAlias` | Turn round: `resolve("2885") is None`, `resolve("NSE:2885")` finds the share |

All paths are under `brokers/tests/`. If another test fails because it looks up a bare Dhan id, qualify it the same way. If production code fails that way, stop and report it: that is the hidden user this task is meant to reveal.

- [ ] **Step 5: Add the full-master check.** `scripts/check_dhan_master_lookup.py`:

```python
"""Check that every row of a Dhan master maps back to itself. Offline, about 15 seconds.

    .venv/bin/python scripts/check_dhan_master_lookup.py runtime/dhan-instruments-YYYY-MM-DD.json
"""
import collections
import pathlib
import sys

from tradex_brokers import DhanBroker
from tradex_brokers.common.instruments import build_instrument_from_row
from tradex_brokers.dhan.master import parse_dhan_master

rows = parse_dhan_master(pathlib.Path(sys.argv[1]).read_bytes(), strict=False)
broker = DhanBroker(transport=None)
broker.load_instruments(rows)
total, wrong, bare = collections.Counter(), collections.Counter(), collections.Counter()
for row in rows:
    try:
        expected = build_instrument_from_row(row).instrument_id
    except ValueError:
        continue
    exchange, security_id = row["exchange"], row["security_id"]
    total[exchange] += 1
    wrong[exchange] += broker.registry.resolve(f"{exchange}:{security_id}") != expected
    bare[exchange] += broker.registry.resolve(security_id) is not None
for exchange in sorted(total):
    print(f"{exchange:9} rows {total[exchange]:7} wrong {wrong[exchange]:6} bare {bare[exchange]:6}")
sys.exit(bool(sum(wrong.values()) or sum(bare.values())))
```

Run it on the newest `runtime/dhan-instruments-*.json`. Expected: `wrong 0` and `bare 0` on every line, exit code 0. On 24 December, before the change, a bare id gave the wrong contract for 17,331 rows: NFO 14,846, CDS 2,374, NSE 46, BSE 41, IDX 24.

- [ ] **Step 6: Run and see them pass**

Run: `bash $TMPDIR/suites.sh t3 'brokers/tests trading/tests/parity runtime/tests/test_instrument_bootstrap.py'`
Expected: no new failures.

- [ ] **Step 7: Commit** as `fix(dhan): stop registering security ids without their segment`.

---

### Task 4: An error answer is never read as "no orders" or "no money"

**Files:**
- Modify: `brokers/src/tradex_brokers/dhan/_orders.py`, `brokers/src/tradex_brokers/dhan/_portfolio.py`, `brokers/src/tradex_brokers/upstox/_orders.py`, `brokers/src/tradex_brokers/upstox/_portfolio.py`, `brokers/src/tradex_brokers/upstox/_marketdata.py`, `runtime/src/tradex_runtime/live_fill_bridge.py` (`_fetch`, about line 223)
- Test: `brokers/tests/contract/test_broker_contract_suite.py`, `runtime/tests/sdk/test_live_fill_bridge_index.py`

**Interfaces:**
- Consumes: `_broker(cls, body, registry=None)` (Task 2). The existing check: Dhan `self._validated(body: object) -> object`, Upstox module function `_validated(body: object) -> object` in `upstox/_marketdata.py`. Both raise through `require_success`.
- Produces: every read below raises `AuthenticationError`, `RateLimitError`, `BrokerUnavailableError` or `SDKError` when the body is an error.

- [ ] **Step 1: Write the failing tests** in the contract suite. New imports: `date` from `datetime`, `OrderId` from `tradex_domain.value_objects`.

```python
ACCOUNT_READS = [
    ("get_order", lambda b: b.get_order(OrderId(value="42"))),
    ("get_orderbook", lambda b: b.get_orderbook()),
    ("get_positions", lambda b: b.get_positions()),
    ("get_holdings", lambda b: b.get_holdings()),
    ("get_account", lambda b: b.get_account()),
    ("trade_book", lambda b: (b.trade_book if isinstance(b, DhanBroker) else b.get_trade_book)()),
]
UPSTOX_READS = [
    ("chain", lambda b: b.get_option_chain(INSTRUMENT, date(2027, 1, 28))),
    ("expired_options", lambda b: b._require().expired_option_contracts("NSE_EQ|INE002A01018", "2026-11-26")),
    ("expired_futures", lambda b: b._require().expired_future_contracts("NSE_EQ|INE002A01018", "2026-11-26")),
    ("expired_candles", lambda b: b._require().expired_candles(
        "NSE_FO|1|26-11-2026", "1minute", "2026-11-25", "2026-11-26")),
]

@pytest.mark.parametrize(("cls", "read"), [
    pytest.param(cls, read, id=f"{cls.__name__}-{name}")
    for cls, reads in ((DhanBroker, ACCOUNT_READS), (UpstoxBroker, ACCOUNT_READS + UPSTOX_READS))
    for name, read in reads])
def test_a_429_body_raises_instead_of_looking_like_data(cls, read):
    with pytest.raises(RateLimitError):
        read(_broker(cls, {"_http_status": 429}))

def test_dhan_account_without_holdings_is_an_empty_list():
    body = {"_http_status": 500, "errorType": "HOLDING_ERROR", "errorCode": "DH-1111",
            "errorMessage": "No holdings available"}
    assert _broker(DhanBroker, body).get_holdings() == []
```

In `test_live_fill_bridge_index.py` add this test. New imports: `logging`, `TradeBookFillIdResolver` from `tradex_runtime.live_fill_bridge`.

```python
def test_failed_trade_book_read_is_logged(caplog):
    def down():
        raise RuntimeError("down")

    with caplog.at_level(logging.WARNING):
        assert TradeBookFillIdResolver(down).next_trades("42", limit=Decimal("1")) == ()
    assert ["down" in r.getMessage() for r in caplog.records] == [True]
```

- [ ] **Step 2: Run and see them fail**

Run: `bash $TMPDIR/suites.sh t4 'brokers/tests/contract/test_broker_contract_suite.py runtime/tests/sdk/test_live_fill_bridge_index.py'`
Expected: `get_order` raises `ValueError`, Upstox `get_account` raises a decimal error, and every other read gives `DID NOT RAISE`. The trade book test finds no log line. The `DH-1111` test already passes; it keeps that answer working after step 3.

- [ ] **Step 3: Implement.** Pass the response body through `_validated` before anything reads it, in these methods and no others:

| File | Methods |
|---|---|
| `dhan/_orders.py` | `get_order`, `get_orderbook`, `get_order_list`, `get_order_by_correlation_id`, `list_super_orders`, `list_forever_orders` |
| `dhan/_portfolio.py` | `get_account`, `profile`, `ledger`, `fund_limits`, `token_status`, `get_positions`, `get_holdings`, `get_trade_history`, `trade_book` |
| `upstox/_orders.py` | `get_order`, `get_orderbook`, `get_order_by_correlation_id` |
| `upstox/_portfolio.py` | `get_account`, `profile`, `ledger`, `fund_limits`, `get_positions`, `get_holdings`, `get_trade_book` |
| `upstox/_marketdata.py` | `get_option_chain`, `expired_option_contracts`, `expired_future_contracts`, `expired_candles` |

Two exceptions. Dhan `get_account` keeps its own rejected-token check first. Dhan `get_holdings` returns `[]` when `errorCode` is `"DH-1111"`, before the check, with a comment that only a third-party client documents the code.

- [ ] **Step 4: Log the failed trade book read.** In `live_fill_bridge._fetch`, in the existing handler, add `log.warning("trade book read failed: %s", exc)` before `return []`. No new handler.

- [ ] **Step 5: Correct the comment** in `test_recorded_rate_limit_response`: reads now raise on a 429 body. `test_recorded_order_rejection_is_loud` stays as it is; a rejected submit keeps its `ValueError`.

- [ ] **Step 6: Run and see them pass**

Run: `bash $TMPDIR/suites.sh t4 'brokers/tests runtime/tests/sdk/test_live_fill_bridge_index.py execution/tests'`
Expected: no new failures.

- [ ] **Step 7: Commit** as `fix(brokers): raise on error bodies in order, account and Upstox chain reads`.

---

### Task 5: A chain without prices says so

**Files:**
- Modify: `domain/src/tradex_domain/options.py` (`OptionChain`, line 67), `brokers/src/tradex_brokers/common/instruments.py` (`option_chain_from_master`), `brokers/src/tradex_brokers/upstox/adapter.py` (`get_option_chain`), `market_data/src/tradex_market_data/quotes.py` (`serialize_chain`, line 127)
- Test: `brokers/tests/contract/test_broker_contract_suite.py`, `market_data/tests/test_quotes.py`

**Interfaces:**
- Produces: `OptionChain.source: str = "broker"`, `OptionChain.priced: bool = True`. The `/api/v1` chain answer gains `"source"` and `"priced"`.

- [ ] **Step 1: Write the failing tests** in the contract suite. New imports: `OptionChain` from `tradex_domain.options`, `CapabilityNotSupportedError` from `tradex_domain.errors`.

```python
SILVER = Equity.of("MCX", "SILVER")

def _silver_rows(prefix):
    return [{"symbol": f"SILVER 226000 {right} 26 MAY 27", "exchange": "MCX", "key": f"{prefix}{sec_id}",
             "security_id": sec_id, "asset_class": "OTHER", "instrument_type": right, "right": right,
             "expiry": "2027-05-26", "strike": 226000.0, "underlying": "SILVER"}
            for right, sec_id in (("CE", "579520"), ("PE", "579521"))]

@pytest.mark.parametrize(("cls", "prefix"), [(DhanBroker, "MCX:"), (UpstoxBroker, "MCX_FO|")])
def test_chain_from_the_master_is_marked_unpriced(cls, prefix):
    broker = cls(transport=None)
    broker.load_instruments(_silver_rows(prefix))
    chain = broker.get_option_chain(SILVER)
    assert len(chain.expiries()) == 1
    assert (chain.source, chain.priced) == ("master", False)

def test_chain_defaults_to_a_priced_broker_chain():
    chain = OptionChain(underlying=SILVER)
    assert (chain.source, chain.priced) == ("broker", True)

def test_upstox_mcx_chain_is_refused_when_the_master_is_not_allowed():
    broker = UpstoxBroker(transport=None)
    broker.load_instruments(_silver_rows("MCX_FO|"))
    with pytest.raises(CapabilityNotSupportedError):
        broker.get_option_chain(SILVER, date(2027, 5, 26), allow_master_fallback=False)
```

In `test_quotes.py`, next to the `MCX:CRUDEOIL` chain test and with its helpers `_setup` and `FakeBroker`:
- `test_chain_answer_says_where_it_came_from`: a chain built with `source="master", priced=False` gives `"source": "master"` and `"priced": False`; a normal one gives `"broker"` and `True`.
- `test_chain_moves_to_the_next_broker_when_the_first_has_none`: with `upstox` preferred and raising `CapabilityNotSupportedError`, the answer is the `dhan` chain.

- [ ] **Step 2: Run and see them fail**

Run: `bash $TMPDIR/suites.sh t5 'brokers/tests/contract/test_broker_contract_suite.py market_data/tests/test_quotes.py'`
Expected: `OptionChain` has no attribute `source`, the refused chain gives `DID NOT RAISE`, and the answer has no `source` key. The next-broker test may already pass; it pins what the refusal relies on.

- [ ] **Step 3: Implement**

1. Add the two fields to `OptionChain`, after `_expiries`.
2. `option_chain_from_master` sets `source="master", priced=False`.
3. Upstox `get_option_chain`, exchanges without a chain endpoint (anything outside NSE, BSE, NFO, BFO, IDX): return the master chain only when `allow_master_fallback` is true and it has expiries. Otherwise raise `CapabilityNotSupportedError` naming the exchange.
4. `serialize_chain` adds `"source": chain.source, "priced": chain.priced`.

- [ ] **Step 4: Run and see them pass**

Run: `bash $TMPDIR/suites.sh t5 'brokers/tests domain/tests market_data/tests interfaces/tests'`
Expected: no new failures.

- [ ] **Step 5: Commit** as `feat(chains): mark chains that carry no prices, and respect a refused master list`.

---

### Task 6: A missing quote is an error, not a price of 0

**Files:**
- Modify: `brokers/src/tradex_brokers/dhan/_marketdata.py` (`ltp`, `ltp_batch`, `quote_batch`, `get_quote`), `brokers/src/tradex_brokers/upstox/_marketdata.py` (the same four)
- Test: `brokers/tests/contract/test_broker_contract_suite.py`

**Interfaces:**
- Consumes: `_broker(cls, body, registry=None)` (Task 2).
- Produces: `ltp` and `get_quote` raise `InstrumentNotFoundError` naming the instrument. `ltp_batch` and `quote_batch` leave the instrument out. `QuoteService` already turns both into `errors[instrument_id]`, so it does not change.

- [ ] **Step 1: Write the failing tests** in the contract suite. New import: `InstrumentNotFoundError` from `tradex_domain.errors`.

```python
def _dhan_quote(rows): return {"status": "success", "data": {"NSE_EQ": rows}}
def _upstox_quote(**row):
    return {"status": "success", "data": {"NSE_EQ:RELIANCE": {"instrument_token": "NSE_EQ|INE002A01018", **row}}}

NO_ROW = [(DhanBroker, _dhan_quote({})), (UpstoxBroker, {"status": "success", "data": {}})]
NO_PRICE = [(DhanBroker, _dhan_quote({"2885": {}})), (UpstoxBroker, _upstox_quote())]

@pytest.mark.parametrize("method", ["ltp", "get_quote"])
@pytest.mark.parametrize(("cls", "body"), NO_ROW + NO_PRICE)
def test_a_missing_quote_raises(cls, body, method):
    with pytest.raises(InstrumentNotFoundError, match="RELIANCE"):
        getattr(_broker(cls, body), method)(INSTRUMENT)

@pytest.mark.parametrize("method", ["ltp_batch", "quote_batch"])
@pytest.mark.parametrize(("cls", "body"), NO_ROW + NO_PRICE)
def test_a_missing_quote_is_left_out_of_a_batch(cls, body, method):
    assert not getattr(_broker(cls, body), method)([INSTRUMENT])

@pytest.mark.parametrize(("cls", "body"), [
    (DhanBroker, _dhan_quote({"2885": {"last_price": 0}})), (UpstoxBroker, _upstox_quote(last_price=0))])
def test_a_zero_the_broker_sent_is_kept(cls, body):
    assert _broker(cls, body).ltp(INSTRUMENT).value == 0

def test_paper_without_a_reference_price_raises():
    broker = PaperBroker()
    broker.reference_price = lambda _: None
    with pytest.raises(InstrumentNotFoundError):
        broker.ltp(INSTRUMENT)
```

- [ ] **Step 2: Run and see them fail**

Run: `bash $TMPDIR/suites.sh t6 brokers/tests/contract/test_broker_contract_suite.py`
Expected: the `raises` tests for Dhan and Upstox give `DID NOT RAISE`, and the Dhan batches return a price of 0 for the row without a price. The kept-zero, paper, Upstox batch and Dhan no-row batch tests already pass; they pin what must not change.

- [ ] **Step 3: Implement.** In both files, decide on the row before building a price: no row, no price key, or a price of `None` counts as missing. Do not test the finished price against 0. `depth` with no row stays an empty book.

If an existing test expects a price of 0 for a missing row, change it to expect the error and name it in the commit message. A test that expects anything else to change is a reason to stop and report.

- [ ] **Step 4: Run and see them pass**

Run: `bash $TMPDIR/suites.sh t6 'brokers/tests market_data/tests interfaces/tests runtime/tests'`
Expected: no new failures.

- [ ] **Step 5: Commit** as `fix(brokers): report a missing quote instead of a price of 0`.

---

### Task 7: Connection and depth limits are readable from each broker

**Files:**
- Modify: `domain/src/tradex_domain/capabilities.py`, `brokers/src/tradex_brokers/common/capabilities.py`, `brokers/src/tradex_brokers/dhan/ws_streams.py` (`_DHAN_MAX_SUBSCRIBE_BATCH`, `_send_frames`)
- Test: `brokers/tests/common/test_capability_anchoring.py`; `brokers/tests/test_dhan_depth_subscribe_cap.py` stays as it is

**Interfaces:**
- Produces, for phase 3, on `BrokerCapabilities`:

| Field | Default | Dhan | Upstox (basic plan) |
|---|---|---|---|
| `feed_connections_per_account: int \| None` | `None` | 5 | 2 |
| `max_stream_instruments_official: int \| None` | `None` | 5000 | 2000 |
| `max_instruments_per_message: int \| None` | `None` | 100 | `None` |
| `depth_instruments_per_connection: int \| None` | `None` | 50 | 50 |
| `changes_mode_in_place: bool` | `False` | `False` | `True` |

`max_stream_instruments` keeps its meaning: the number we use today (1000 and 500).

- [ ] **Step 1: Write the failing tests** in `test_capability_anchoring.py`

```python
def test_feed_limits():
    def limits(c):
        return (c.feed_connections_per_account, c.max_stream_instruments_official, c.max_instruments_per_message,
                c.depth_instruments_per_connection, c.changes_mode_in_place)
    assert limits(dhan_capabilities()) == (5, 5000, 100, 50, False)
    assert limits(upstox_capabilities()) == (2, 2000, None, 50, True)
    assert limits(paper_capabilities()) == (None, None, None, None, False)

def test_history_window_is_the_same_in_both_limit_tables():
    for name, table in (("dhan", dhan_capabilities()), ("upstox", upstox_capabilities())):
        assert LIMITS_BY_BROKER[name].max_intraday_days == table.max_history_days
```

`LIMITS_BY_BROKER` comes from `tradex_config.broker_limits`.

- [ ] **Step 2: Run and see it fail**

Run: `bash $TMPDIR/suites.sh t7 brokers/tests/common/test_capability_anchoring.py`
Expected: no attribute `feed_connections_per_account`. The history test already passes; it stops the two tables drifting apart.

- [ ] **Step 3: Implement.** Add the fields and values. Comment on two of them: Upstox allows 5 connections on Plus, and `changes_mode_in_place` describes the venue, since our Upstox stream does not send `change_mode` yet. In `ws_streams.py` delete `_DHAN_MAX_SUBSCRIBE_BATCH` and read `dhan_capabilities().max_instruments_per_message` in `_send_frames`.

- [ ] **Step 4: Run and see them pass**

Run: `bash $TMPDIR/suites.sh t7 'brokers/tests domain/tests interfaces/tests'`
Expected: no new failures. `test_depth_subscribe_chunks_at_100` still sends 100, 100 and 50.

- [ ] **Step 5: Commit** as `feat(brokers): publish feed connection, message and depth limits in capabilities`.

---

### Task 8: A failed token refresh does not stop a token that still works

**Files:**
- Modify: `brokers/src/tradex_brokers/common/token_lifecycle.py` (`MintTokenManager._ensure_token_from_state`, line 491)
- Test: `brokers/tests/common/test_token_lifecycle.py`, class `TestMintTokenManagerMintMode`

**Interfaces:**
- Produces: no new name. `ensure_token()` returns the current token when a refresh fails before the token's real expiry.

- [ ] **Step 1: Write the failing tests**

```python
def _refresh_manager():
    now, calls = [0.0], []
    def mint():
        calls.append(now[0])
        if len(calls) > 1:
            raise AuthenticationError("mint refused")
        return TokenMintResult(token="first", expires_at=3600.0)
    return MintTokenManager(mint=mint, refresh_buffer_seconds=600.0, clock=lambda: now[0]), now, calls

def test_failed_refresh_keeps_a_token_that_is_still_valid(caplog):
    mgr, now, calls = _refresh_manager()
    assert mgr.ensure_token() == "first"
    now[0] = 3100.0
    with caplog.at_level(logging.WARNING):
        assert [mgr.ensure_token(), mgr.ensure_token()] == ["first", "first"]
    assert calls == [0.0, 3100.0]  # one try, then a 60 s pause
    assert "refresh failed" in caplog.text and "first" not in caplog.text
    now[0] = 3161.0
    assert mgr.ensure_token() == "first"
    assert calls == [0.0, 3100.0, 3161.0]

def test_failed_refresh_raises_once_the_token_has_expired():
    mgr, now, _ = _refresh_manager()
    mgr.ensure_token()
    now[0] = 3601.0
    with pytest.raises(AuthenticationError):
        mgr.ensure_token()

def test_failed_refresh_never_returns_a_rejected_token():
    mgr, now, _ = _refresh_manager()
    mgr.ensure_token()
    now[0] = 3100.0
    with pytest.raises(AuthenticationError):
        mgr.ensure_token(rejected_token="first")

def test_persisted_token_without_a_mint_is_used_until_it_expires(tmp_path):
    now, path = [0.0], tmp_path / "token.json"
    options = {"refresh_buffer_seconds": 600.0, "clock": lambda: now[0]}
    MintTokenManager(path, mint=lambda: TokenMintResult(token="first", expires_at=3600.0), **options).ensure_token()
    reader = MintTokenManager(path, **options)
    now[0] = 3100.0
    assert reader.ensure_token() == "first"
    now[0] = 3601.0
    with pytest.raises(AuthenticationError):
        reader.ensure_token()
```

- [ ] **Step 2: Run and see them fail**

Run: `bash $TMPDIR/suites.sh t8 brokers/tests/common/test_token_lifecycle.py`
Expected: the first and last tests raise `AuthenticationError` at 3100 s. The other two already pass; they pin the two cases where an old token must never be used.

- [ ] **Step 3: Implement** in `_ensure_token_from_state`. The new path applies only when all of these hold: no `rejected_token`, no `force_refresh`, and `clock() < state.expires_at` (the real expiry, without the buffer).

1. If the last refresh failed less than 60 seconds ago, return `state.token`.
2. Otherwise try the mint. On `(SDKError, OSError, ValueError)`, log a warning that starts with `token refresh failed` and gives the error's class name only, remember the time in `self._refresh_retry_at`, and return `state.token`. Do not catch `Exception`.
3. A manager without a mint also returns `state.token` here.

In every other case the error propagates as today.

- [ ] **Step 4: Run and see them pass**

Run: `bash $TMPDIR/suites.sh t8 brokers/tests`
Expected: no new failures.

- [ ] **Step 5: Commit** as `fix(brokers): keep a valid token when its refresh fails`.

---

### Task 9: Final checks, then one live session

**Files:**
- Modify: `docs/architecture-review/2026-12-23-trading-platform-architecture-review.md` (results, section 16 rows 6 and 10)

**Interfaces:**
- Consumes: `scripts/check_dhan_master_lookup.py` (Task 3), the baseline files from "Before Task 1".

- [ ] **Step 1: Run every test.** `bash $TMPDIR/suites.sh final`. Expected: no new failures.
- [ ] **Step 2: Run the repo's gates.**

| Command (each with `.venv/bin/python` unless shown) | Expected |
|---|---|
| `scripts/broad_handler_ratchet.py --check $TMPDIR/suites/b2-handlers.json` | exit 0, `brokers` still 44 |
| `scripts/ruff_ratchet.py` | no count above `b2-ruff.txt` |
| `scripts/mypy_ratchet.py` | no count above `b2-mypy.txt` |
| `.venv/bin/lint-imports` | 0 broken |

- [ ] **Step 3: Check the whole master.** Run `scripts/check_dhan_master_lookup.py` on that day's `runtime/dhan-instruments-*.json`. Expected: `wrong 0`, `bare 0` on every line. This is the phase's acceptance number (16,020 NFO rows in the review, 0 allowed).

- [ ] **Step 4: Ask the user to run the account check.** Paper mode never calls these reads, and the script needs `.env.local`, which agents may not read. It only reads, and prints counts and no account data. Outside market hours, once with `dhan` and once with `upstox`:

```python
import sys
from tradex_config.env import load_env_file
from tradex_runtime.live import build_broker_from_env

load_env_file(".env.local")
broker = build_broker_from_env(sys.argv[1])
broker.connect()
try:
    trades = broker.trade_book if sys.argv[1] == "dhan" else broker.get_trade_book
    for name, read in (("orders", broker.get_orderbook), ("positions", broker.get_positions),
                       ("holdings", broker.get_holdings), ("trades", trades)):
        try:
            print(name, len(read()))
        except Exception as exc:
            print(name, "FAILED", type(exc).__name__)  # the message can hold a whole row
    print("account", type(broker.get_account()).__name__)
finally:
    broker.close()
```

Expected: a count on every line that matches the broker's own app. `FAILED` on an empty account means the broker reports "nothing there" as an error; add that code beside `DH-1111` with a test.

- [ ] **Step 5: Restart the gateway**, only after the user agrees, outside 09:15–15:30 IST, and after phase 1b's own live check has passed. Otherwise the two results cannot be told apart.
- [ ] **Step 6: Run one full paper session.** Then check the gateway log and the recording:
  - `dhan_unmapped_frame` lines: each names a segment and id. Look each one up in the master. A contract the app subscribed to is a fault; anything else is expected.
  - Skipped-row and `token refresh failed` lines: 0 expected in paper mode.
  - The phase 1b depth numbers (`scripts/depth_presence.py`) are not worse than in the 1b check.
- [ ] **Step 7: Record the results** in the review document: what was measured, on which day, and what was not. Set section 16 row 6 (ids that resolve wrongly) and row 10 (errors never returned as data) from the results. Commit as `docs(review): record the phase 2 result`.
