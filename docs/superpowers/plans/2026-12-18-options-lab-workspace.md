# Options Lab Single-Workspace Redesign — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn `/options` into one workspace where a single market-context bar owns underlying/expiry/spot, the option chain is the strike picker for the strategy legs, and payoff / scenarios / Greeks are tabs over one server result.

**Architecture:** The chain endpoint's real payload (`expiries[].pairs`) is mapped into the existing `OptionsChainData` view; the backend adds a server-marked `atm_strike`. `OptionsLab` owns one draft in `useAnalysisState("options")` and fetches the chain itself; `MarketContextBar` renders the market inputs (read-only when chain-backed, editable in manual mode), `OptionChainPicker` renders the strike ladder (controlled, no fetch, no forms), `StrategyBuilder` keeps only legs/presets/assumptions, and the result column shows one KPI strip plus a 3-tab analysis area. All numbers still come from the server.

**Tech Stack:** FastAPI (Python 3.13) core route helper, React 19 + TypeScript + Vite + Vitest (jsdom), Tailwind, i18next, ECharts (existing charts untouched).

**Spec:** Inline design summary below (the agreed OptionsLab workspace review, 2026-12-18). No other spec doc exists for this cut.

## 0. Design summary (spec)

- One page (`/options`), no new route.
- **Market context bar** owns: underlying, expiry date, spot, days to expiry, source badge (`Live chain` / `Chain snapshot` / `Manual`), load/retry, loading/error. Spot and days are read-only when the chain supplies a reference price; editable in manual mode.
- **Strategy rail** = `StrategyBuilder` (template chips grouped Buying / Spreads / Neutral, legs table with focused-leg highlight, assumptions fold holding volatility, risk-free rate, multiplier, underlying units, commission) + `OptionChainPicker` directly beneath it (no `<details>`, no ticker/expiry form of its own).
- **Chain picker**: click a Call/Put cell → set the focused leg's type, strike and premium (copied from the row's server `last_price`); `+` adds a leg at that strike/side. ATM badge comes from server `atm_strike`; near-ATM window of 7 strikes unless "Show all strikes".
- **Result column**: KPI strip (Entry cost, Breakevens, Max profit, Max loss) then tabs **Payoff** (chart + exports + `PayoffComparisons`), **Scenarios** (custom expiry spots input + expiry-scenarios table + `StrategyScenarioComparison` + spot×IV matrix + limitations), **Greeks & Surface** (`GreeksCards` + `VolatilitySurfaceGrid`).
- No financial arithmetic in the browser. Date helpers live in `frontend/lib/options.ts` (already lint-exempt for input construction/date formatting).

**Not in this cut (explicitly skipped):** chain-derived volatility-surface observations (surface keeps its manual what-if inputs), auto-filling IV from ATM chain IV (volatility stays a user assumption), margin modelling, option-strategy catalog/backtests, pin-snapshot compare redesign (existing compare components are kept, only relocated), deleting unused legacy `options.chain.*` locale keys (locale parity requires touching all locales; harmless).

## Global Constraints

- Run tests and edits **in this checkout**, never in a worktree: the shared `.venv` is editable-installed against the main checkout (`CLAUDE.md` standing lesson 1).
- Every number shown in the UI is server-computed. `node frontend/lint-ui.mjs` (run from `vibe-trading/`) must stay clean; never add arithmetic on wire fields (`strike`, `spot`, `ltp`, `premium`, `implied_volatility`, …) outside the existing allow-list.
- Missing/unavailable values render `—` or an error message; never invent a spot, ATM strike, or premium.
- `frontend/i18n/__tests__/i18n.test.ts` enforces key parity and `{{variable}}` parity across all 11 locale files; every new key goes into every locale file.
- `npm run lint` from `vibe-trading/` is `tsc --noEmit` (tests are excluded from tsc; vitest uses esbuild).
- Frontend tests: `cd vibe-trading && npx vitest run <path>` (or `npm run test:frontend` for all).
- Backend tests: `.venv/bin/python -m pytest trading/tests/interface/test_fastapi_app.py -q -k option_chain` from repo root.
- Do not change `interfaces/contracts/schema.json`: `OptionChainResponse.expiries` is already `list[dict[str, Any]]`, so adding a dict key needs no schema regen.
- Every task ends with a commit. Do not push.

## File Structure

| File | Responsibility | Action |
|---|---|---|
| `interfaces/src/tradex_interfaces/routes/_market_helpers.py` | Chain serialization; add server `atm_strike` per expiry | Modify |
| `trading/tests/interface/test_fastapi_app.py` | Chain serialization tests | Modify |
| `vibe-trading/frontend/lib/options.ts` | ISO/epoch date helpers, `daysToExpiry`, preset categories, optional `delta` on chain rows | Modify |
| `vibe-trading/frontend/lib/__tests__/options.test.ts` | Helper + preset tests | Modify |
| `vibe-trading/frontend/lib/api.ts` | `getOptionsChain` maps core `expiries[].pairs` payload, sends ISO expiry | Modify |
| `vibe-trading/frontend/lib/__tests__/api.test.ts` | Chain mapper tests | Modify |
| `vibe-trading/frontend/i18n/locales/*.json` | New `options.context/views/presets.categories/chain` keys + en copy | Modify |
| `vibe-trading/frontend/i18n/__tests__/i18n.test.ts` | Pin new key presence | Modify |
| `vibe-trading/frontend/components/options/MarketContextBar.tsx` | Single market-context control owner | Create |
| `vibe-trading/frontend/components/options/__tests__/MarketContextBar.test.tsx` | Component tests | Create |
| `vibe-trading/frontend/components/options/OptionChainPicker.tsx` | Controlled strike-picker ladder | Create |
| `vibe-trading/frontend/components/options/__tests__/OptionChainPicker.test.tsx` | Component tests | Create |
| `vibe-trading/frontend/components/options/StrategyBuilder.tsx` | Grouped presets, focused leg, assumptions fold; drop spot/expiry/spots inputs | Modify |
| `vibe-trading/frontend/components/options/__tests__/StrategyBuilder.test.tsx` | Tests for grouping/focus/removed inputs | Modify |
| `vibe-trading/frontend/pages/OptionsLab.tsx` | One draft, chain fetch, context bar + picker + builder + tabs | Modify |
| `vibe-trading/frontend/pages/__tests__/OptionsLab.test.tsx` | Page tests updated + chain/tabs tests | Modify |
| `vibe-trading/frontend/components/options/OptionsChainTable.tsx` | Old self-fetching chain table | Delete |
| `vibe-trading/frontend/components/options/__tests__/OptionsChainTable.test.tsx` | Old tests | Delete |
| `vibe-trading/frontend/components/options/__tests__/OptionsChainLanguage.test.tsx` | Old tests | Delete |
| `vibe-trading/frontend/lint-ui.config.json` | Remove exception entry for deleted file | Modify |

---

### Task 1: Backend — chain serialization reports `atm_strike`

**Files:**
- Modify: `interfaces/src/tradex_interfaces/routes/_market_helpers.py`
- Modify: `trading/tests/interface/test_fastapi_app.py`

**Interfaces:**
- Consumes: `OptionChain.expiries()` entries (`Expiry.expiry_date`, `.pairs`, `.reference_price`; `OptionPair.strike.value`).
- Produces: each serialized expiry dict gains `"atm_strike": str | None` (nearest listed strike to `reference_price`, `None` when either is missing). Frontend Task 3 reads `expiries[].atm_strike`.

- [ ] **Step 1: Write the failing tests**

In `trading/tests/interface/test_fastapi_app.py`, in `test_option_chain_endpoint_resolves_and_serializes` (around line 367-375), add after `assert len(exp["pairs"]) == 1`:

```python
    # No reference price on this fixture: no ATM strike is invented.
    assert exp["atm_strike"] is None
```

Add a new test right after `test_option_chain_endpoint_resolves_and_serializes`:

```python
def test_option_chain_static_reports_nearest_atm_strike():
    """The static chain carries the server-marked strike nearest the reference price."""
    app = create_app(session=_make_nfo_chain_session())
    client = TestClient(app)

    r = client.get("/api/market/option-chain/NIFTY")
    assert r.status_code == 200
    exp = r.json()["expiries"][0]
    assert exp["reference_price"] == "23200"
    assert exp["atm_strike"] == "23000"
```

In `test_option_chain_live_nfo_attaches_greeks_and_oi` (live enrichment), after `pairs = data["expiries"][0]["pairs"]`, add:

```python
    assert data["expiries"][0]["atm_strike"] == "23000"
```

(`_make_nfo_chain_session` has reference price `23200` and strikes `23000`, `23500`; `23000` is nearest.)

- [ ] **Step 2: Run the tests to verify they fail**

Run:
```bash
.venv/bin/python -m pytest trading/tests/interface/test_fastapi_app.py -q -k "option_chain"
```
Expected: FAIL with `KeyError: 'atm_strike'`.

- [ ] **Step 3: Implement `_atm_strike` and wire it into both serializers**

In `interfaces/src/tradex_interfaces/routes/_market_helpers.py`, add before `serialize_option_chain`:

```python
def _atm_strike(pairs: Any, reference_price: Any) -> str | None:
    """Nearest listed strike to *reference_price* as a string, or None without both."""
    if reference_price is None or not pairs:
        return None
    reference = float(reference_price.value)
    nearest = min(pairs, key=lambda pair: abs(float(pair.strike.value) - reference))
    return str(nearest.strike.value)
```

In `serialize_option_chain`, add `"atm_strike"` to each expiry dict:

```python
    for exp in chain.expiries():
        expiries.append(
            {
                "expiry": exp.expiry_date.isoformat(),
                "reference_price": (
                    str(exp.reference_price.value) if exp.reference_price is not None else None
                ),
                "atm_strike": _atm_strike(exp.pairs, exp.reference_price),
                "pairs": [
                    {
                        "strike": str(p.strike.value),
                        "call": str(p.call.instrument_id),
                        "put": str(p.put.instrument_id),
                        **({"call_leg": dict(p.call_leg)} if getattr(p, "call_leg", None) else {}),
                        **({"put_leg": dict(p.put_leg)} if getattr(p, "put_leg", None) else {}),
                    }
                    for p in exp.pairs
                ],
            }
        )
```

In `enrich_chain_live`, add `"atm_strike"` to each entry appended to `out_expiries`:

```python
        out_expiries.append(
            {
                "expiry": exp.expiry_date.isoformat(),
                "reference_price": (
                    str(exp.reference_price.value) if exp.reference_price is not None else None
                ),
                "atm_strike": _atm_strike(exp.pairs, exp.reference_price),
                "pairs": pairs_out,
            }
        )
```

- [ ] **Step 4: Run the tests to verify they pass**

Run:
```bash
.venv/bin/python -m pytest trading/tests/interface/test_fastapi_app.py -q -k "option_chain"
```
Expected: PASS (all `option_chain` tests).

- [ ] **Step 5: Commit**

```bash
git add interfaces/src/tradex_interfaces/routes/_market_helpers.py trading/tests/interface/test_fastapi_app.py
git commit -m "feat(options): chain serialization reports the server-marked atm_strike"
```

---

### Task 2: Frontend lib — date helpers, preset categories, chain `delta`

**Files:**
- Modify: `vibe-trading/frontend/lib/options.ts`
- Modify: `vibe-trading/frontend/lib/__tests__/options.test.ts`

**Interfaces:**
- Produces:
  - `isoDateToEpochSeconds(iso: string): number | null` — UTC midnight of `YYYY-MM-DD` as epoch seconds.
  - `epochSecondsToIsoDate(sec: number): string | null` — `YYYY-MM-DD` UTC.
  - `daysToExpiry(expiryIso: string, now?: Date): number | null` — calendar-day difference, minimum 1.
  - `PresetCategory = "buying" | "spreads" | "neutral"`, `StrategyPreset.category: PresetCategory`, `PRESET_CATEGORIES: readonly PresetCategory[]`.
  - `OptionsContractRow.delta?: number | null`.

- [ ] **Step 1: Write the failing tests**

Append to `vibe-trading/frontend/lib/__tests__/options.test.ts` (add imports `daysToExpiry, epochSecondsToIsoDate, isoDateToEpochSeconds, PRESET_CATEGORIES` to the existing `from "../options"` import block):

```ts
describe("chain date helpers", () => {
  it("round-trips a UTC calendar date", () => {
    const epoch = Date.UTC(2026, 11, 24) / 1000;
    expect(isoDateToEpochSeconds("2026-12-24")).toBe(epoch);
    expect(epochSecondsToIsoDate(epoch)).toBe("2026-12-24");
  });

  it("rejects malformed dates and non-positive epochs", () => {
    expect(isoDateToEpochSeconds("24-12-2026")).toBeNull();
    expect(isoDateToEpochSeconds("")).toBeNull();
    expect(epochSecondsToIsoDate(0)).toBeNull();
    expect(epochSecondsToIsoDate(Number.NaN)).toBeNull();
  });

  it("counts calendar days to expiry with a floor of one", () => {
    expect(daysToExpiry("2026-12-24", new Date("2026-12-18T09:00:00Z"))).toBe(6);
    expect(daysToExpiry("2026-12-18", new Date("2026-12-18T09:00:00Z"))).toBe(1);
    expect(daysToExpiry("2026-12-10", new Date("2026-12-18T09:00:00Z"))).toBe(1);
    expect(daysToExpiry("bad", new Date("2026-12-18T09:00:00Z"))).toBeNull();
  });
});

describe("strategy preset categories", () => {
  it("assigns each preset to one of the three ordered categories", () => {
    expect(PRESET_CATEGORIES).toEqual(["buying", "spreads", "neutral"]);
    for (const preset of STRATEGY_PRESETS) {
      expect(PRESET_CATEGORIES).toContain(preset.category);
    }
    expect(STRATEGY_PRESETS.filter((p) => p.category === "spreads").map((p) => p.id)).toEqual([
      "bull_call_spread", "bear_put_spread", "bull_put_spread", "bear_call_spread",
    ]);
    expect(STRATEGY_PRESETS.filter((p) => p.category === "buying").map((p) => p.id)).toEqual([
      "long_call", "long_put", "long_straddle", "long_strangle",
    ]);
    expect(STRATEGY_PRESETS.filter((p) => p.category === "neutral").map((p) => p.id)).toEqual([
      "iron_condor", "iron_butterfly", "call_butterfly", "ratio_call_spread",
    ]);
  });
});
```

- [ ] **Step 2: Run the test file to verify it fails**

Run:
```bash
cd vibe-trading && npx vitest run frontend/lib/__tests__/options.test.ts
```
Expected: FAIL — `daysToExpiry` / `PRESET_CATEGORIES` not exported.

- [ ] **Step 3: Implement the helpers and categories**

In `vibe-trading/frontend/lib/options.ts`:

1. Add `delta?: number | null;` to `OptionsContractRow` (after `implied_volatility`):

```ts
  implied_volatility: number | null;
  /** Broker-supplied delta when the chain carries greeks. */
  delta?: number | null;
  in_the_money: boolean;
```

2. Add the date helpers next to `expirationLabel`:

```ts
/** Epoch seconds of the UTC midnight of a `YYYY-MM-DD` date, or null when malformed. */
export function isoDateToEpochSeconds(iso: string): number | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso.trim());
  if (!match) return null;
  const ms = Date.UTC(Number(match[1]), Number(match[2]) - 1, Number(match[3]));
  return Number.isFinite(ms) ? Math.round(ms / 1000) : null;
}

/** `YYYY-MM-DD` UTC calendar date of epoch seconds, or null when non-positive. */
export function epochSecondsToIsoDate(sec: number): string | null {
  if (!Number.isFinite(sec) || sec <= 0) return null;
  return new Date(sec * 1000).toISOString().slice(0, 10);
}

/** Calendar days from *now* (UTC date) to a `YYYY-MM-DD` expiry; floor of 1, null when malformed. */
export function daysToExpiry(expiryIso: string, now: Date = new Date()): number | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(expiryIso.trim());
  if (!match) return null;
  const expiry = Date.UTC(Number(match[1]), Number(match[2]) - 1, Number(match[3]));
  const today = Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate());
  return Math.max(1, Math.round((expiry - today) / 86_400_000));
}
```

3. Add the category type/order and the `category` field on each preset:

```ts
export type PresetCategory = "buying" | "spreads" | "neutral";

export const PRESET_CATEGORIES: readonly PresetCategory[] = ["buying", "spreads", "neutral"];

export interface StrategyPreset {
  id: string;
  /** i18n key of the display name (options.presets.*). */
  nameKey: string;
  category: PresetCategory;
  /** Generate legs parameterized by the underlying spot S. */
  buildLegs: (spot: number) => OptionLeg[];
}
```

Add `category` to each entry of `STRATEGY_PRESETS`:
- `long_call`, `long_put`, `long_straddle`, `long_strangle` → `category: "buying"`
- `bull_call_spread`, `bear_put_spread`, `bull_put_spread`, `bear_call_spread` → `category: "spreads"`
- `iron_condor`, `iron_butterfly`, `call_butterfly`, `ratio_call_spread` → `category: "neutral"`

- [ ] **Step 4: Run the test file to verify it passes**

Run:
```bash
cd vibe-trading && npx vitest run frontend/lib/__tests__/options.test.ts
```
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add vibe-trading/frontend/lib/options.ts vibe-trading/frontend/lib/__tests__/options.test.ts
git commit -m "feat(options): chain date helpers and grouped preset categories"
```

---

### Task 3: Frontend API — map the core chain payload

**Files:**
- Modify: `vibe-trading/frontend/lib/api.ts`
- Modify: `vibe-trading/frontend/lib/__tests__/api.test.ts`

**Interfaces:**
- Consumes: `isoDateToEpochSeconds`, `epochSecondsToIsoDate`, `OptionsContractRow` from `./options`; core payload `{underlying, live?, expiries: [{expiry, reference_price, atm_strike, pairs: [{strike, call, put, call_live?, put_live?, call_leg?, put_leg?}]}]}` (Task 1's `atm_strike`).
- Produces: `api.getOptionsChain(ticker, expiration?, _nearSpotCount?, signal?)` returns `{ok, market: "IN", source: wire.live ? "live" : "core", data: OptionsChainData}` where rows are merged from `*_leg` + `*_live` and `underlying_price`/`atm_strike` come from the selected expiry entry.

- [ ] **Step 1: Write the failing tests**

Append to `vibe-trading/frontend/lib/__tests__/api.test.ts`:

```ts
describe("options chain client", () => {
  beforeEach(() => {
    vi.stubGlobal("localStorage", { getItem: vi.fn(() => ""), setItem: vi.fn(), removeItem: vi.fn() });
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.resetModules();
  });

  it("maps the core expiries/pairs payload and sends the expiry as an ISO date", async () => {
    const epoch = Date.UTC(2026, 11, 24) / 1000;
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({
      underlying: "IDX:NIFTY",
      live: true,
      expiries: [{
        expiry: "2026-12-24",
        reference_price: "25607.3",
        atm_strike: "25600",
        pairs: [{
          strike: "25600",
          call: "NFO:NIFTY-24DEC-25600-CE",
          put: "NFO:NIFTY-24DEC-25600-PE",
          call_live: { ltp: "120.5", oi: "1000", volume: "50", greeks: { delta: 0.55 } },
          call_leg: { ltp: 118, bid: 119, ask: 121, iv: 0.14 },
          put_live: null,
          put_leg: { ltp: 95, iv: 0.16, greeks: { delta: -0.45 } },
        }],
      }],
    }));
    vi.stubGlobal("fetch", fetchMock);
    const { api } = await loadApiModule();
    const res = await api.getOptionsChain("NIFTY", epoch);

    expect(fetchMock.mock.calls[0][0]).toBe("/api/market/option-chain/NIFTY?expiry=2026-12-24");
    expect(res.ok).toBe(true);
    expect(res.source).toBe("live");
    expect(res.data).toMatchObject({
      ticker: "NIFTY",
      underlying_price: 25607.3,
      atm_strike: 25600,
      expiration: epoch,
      expirations: [epoch],
      calls_count: 1,
      puts_count: 1,
    });
    expect(res.data!.calls[0]).toMatchObject({
      contract_symbol: "NFO:NIFTY-24DEC-25600-CE",
      strike: 25600,
      last_price: 120.5,
      bid: 119,
      ask: 121,
      volume: 50,
      open_interest: 1000,
      implied_volatility: 0.14,
      delta: 0.55,
      expiration: epoch,
    });
    expect(res.data!.puts[0]).toMatchObject({
      contract_symbol: "NFO:NIFTY-24DEC-25600-PE",
      strike: 25600,
      last_price: 95,
      implied_volatility: 0.16,
      delta: -0.45,
    });
  });

  it("leaves spot and ATM null when the chain carries no reference price", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({
      underlying: "MCX:GOLD",
      expiries: [{
        expiry: "2026-12-30",
        reference_price: null,
        atm_strike: null,
        pairs: [{ strike: "120000", call: "MCX:GOLD-CE", put: "MCX:GOLD-PE" }],
      }],
    })));
    const { api } = await loadApiModule();
    const res = await api.getOptionsChain("MCX:GOLD");

    expect(res.source).toBe("core");
    expect(res.data?.underlying_price).toBeNull();
    expect(res.data?.atm_strike).toBeNull();
    expect(res.data?.calls[0]).toMatchObject({ strike: 120000, last_price: null, delta: null });
  });
});
```

- [ ] **Step 2: Run the test to verify it fails**

Run:
```bash
cd vibe-trading && npx vitest run frontend/lib/__tests__/api.test.ts
```
Expected: FAIL — first test's URL has no `?expiry=` (epoch number was sent) and counts are 0 / fields null because `wire.strikes` is absent.

- [ ] **Step 3: Replace the `getOptionsChain` mapper**

In `vibe-trading/frontend/lib/api.ts`:

1. Change the `./options` import to a mixed value/type import:

```ts
import {
  epochSecondsToIsoDate,
  isoDateToEpochSeconds,
  type OptionsContractRow,
  type OptionsPayoffRequest,
  type OptionsPayoffResponse,
  type OptionsStrategyCompareRequest,
  type OptionsStrategyCompareResponse,
  type VolatilitySurfaceRequest,
  type VolatilitySurfaceResponse,
} from "./options";
```

2. Replace the whole `getOptionsChain` method body (from `getOptionsChain: async (...) => {` through its closing `},` before `/* runtime health (core) */`) with:

```ts
  getOptionsChain: async (ticker: string, expiration?: number, _nearSpotCount?: number, signal?: AbortSignal) => {
    void _nearSpotCount;
    const expiryIso = expiration === undefined ? undefined : epochSecondsToIsoDate(expiration);
    const wire = await getJson<S["OptionChainResponse"]>(
      `/api/market/option-chain/${encodeURIComponent(ticker)}${qs({ expiry: expiryIso ?? undefined })}`,
      { signal },
    );
    // Core chain payload: expiries[] -> pairs[] with call/put instrument ids and
    // optional call_leg / put_leg / call_live / put_live dicts. Copy server
    // values into the table view; nothing is derived here.
    type LegWire = Record<string, unknown>;
    type ExpiryWire = {
      expiry?: string;
      reference_price?: unknown;
      atm_strike?: unknown;
      pairs?: Array<Record<string, unknown>>;
    };
    const expiryEntries = (wire.expiries ?? []) as ExpiryWire[];
    const selected =
      expiryEntries.find((entry) => entry.expiry === expiryIso) ?? expiryEntries[0];
    const toEpoch = (iso: string | undefined) => isoDateToEpochSeconds(iso ?? "") ?? 0;
    const selectedEpoch = toEpoch(selected?.expiry ?? expiryIso);
    const asObject = (raw: unknown): LegWire =>
      raw && typeof raw === "object" ? (raw as LegWire) : {};
    const toRow = (
      pair: Record<string, unknown>,
      side: "call" | "put",
    ): OptionsContractRow => {
      const base = asObject(pair[`${side}_leg`]);
      const live = asObject(pair[`${side}_live`]);
      const merged = { ...base, ...live };
      const greeks = asObject(
        live.greeks && typeof live.greeks === "object" ? live.greeks : base.greeks,
      );
      const instrumentId = pair[side];
      return {
        contract_symbol: str(merged.instrument_id ?? instrumentId),
        strike: Number(pair.strike ?? 0),
        last_price: numOrNull(merged.ltp ?? merged.last_price),
        bid: numOrNull(merged.bid),
        ask: numOrNull(merged.ask),
        volume: numOrNull(merged.volume),
        open_interest: numOrNull(merged.oi ?? merged.open_interest),
        implied_volatility: numOrNull(merged.iv ?? merged.implied_volatility),
        delta: numOrNull(greeks.delta ?? merged.delta),
        in_the_money: merged.in_the_money === true,
        expiration: selectedEpoch,
      };
    };
    const calls: OptionsContractRow[] = [];
    const puts: OptionsContractRow[] = [];
    for (const pair of selected?.pairs ?? []) {
      calls.push(toRow(pair, "call"));
      puts.push(toRow(pair, "put"));
    }
    return {
      ok: true,
      error: undefined as string | undefined,
      market: "IN",
      source: wire.live ? "live" : "core",
      data: {
        ticker,
        underlying_price: numOrNull(selected?.reference_price),
        atm_strike: numOrNull(selected?.atm_strike),
        expiration: selectedEpoch,
        expirations: expiryEntries
          .map((entry) => toEpoch(entry.expiry))
          .filter((epoch) => epoch > 0),
        calls_count: calls.length,
        puts_count: puts.length,
        calls,
        puts,
      },
    };
  },
```

- [ ] **Step 4: Run the tests to verify they pass**

Run:
```bash
cd vibe-trading && npx vitest run frontend/lib/__tests__/api.test.ts frontend/lib/__tests__/options.test.ts frontend/lib/__tests__/api.contract.test.ts frontend/lib/__tests__/api.schema-contract.test.ts
```
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add vibe-trading/frontend/lib/api.ts vibe-trading/frontend/lib/__tests__/api.test.ts
git commit -m "fix(options): map the core chain expiries/pairs payload in the client"
```

---

### Task 4: i18n — add workspace keys to every locale

**Files:**
- Modify: `vibe-trading/frontend/i18n/locales/*.json` (11 locales)
- Modify: `vibe-trading/frontend/i18n/__tests__/i18n.test.ts`

**Interfaces:**
- Produces keys used by Tasks 5–8: `options.context.*`, `options.context.source.*`, `options.views.*`, `options.presets.categories.*`, `options.chain.{pickerHint,pickCall,pickPut,addCall,addPut,colCall,colStrike,colPut,pickExpiry}`; en values for `options.subtitle` and `options.chain.title`.

- [ ] **Step 1: Write the failing test**

In `vibe-trading/frontend/i18n/__tests__/i18n.test.ts`, add after the `describe("i18n locale parity", ...)` block (before the interpolation parity section):

```ts
describe("Options Lab workspace keys", () => {
  it.each([
    "options.context.label",
    "options.context.underlying",
    "options.context.expiry",
    "options.context.spot",
    "options.context.daysToExpiry",
    "options.context.load",
    "options.context.loading",
    "options.context.manualHint",
    "options.context.source.live",
    "options.context.source.core",
    "options.context.source.manual",
    "options.views.label",
    "options.views.payoff",
    "options.views.scenarios",
    "options.views.greeks",
    "options.presets.categories.buying",
    "options.presets.categories.spreads",
    "options.presets.categories.neutral",
    "options.chain.pickerHint",
    "options.chain.pickCall",
    "options.chain.pickPut",
    "options.chain.addCall",
    "options.chain.addPut",
    "options.chain.colCall",
    "options.chain.colStrike",
    "options.chain.colPut",
    "options.chain.pickExpiry",
  ])("defines %s in en.json", (key) => {
    expect(hasPath(en as unknown as Record<string, unknown>, key)).toBe(true);
  });
});
```

- [ ] **Step 2: Run the test to verify it fails**

Run:
```bash
cd vibe-trading && npx vitest run frontend/i18n/__tests__/i18n.test.ts
```
Expected: FAIL on the missing `options.context.*` paths.

- [ ] **Step 3: Merge the keys into all locale files**

Run from `vibe-trading/`:

```bash
python3 - <<'PY'
import json, pathlib

NEW = {
    "context": {
        "label": "Market context",
        "underlying": "Underlying",
        "expiry": "Expiry",
        "spot": "Spot",
        "daysToExpiry": "Days to expiry",
        "load": "Load chain",
        "loading": "Loading chain…",
        "manualHint": "No chain price — edit spot and days to expiry.",
        "source": {
            "live": "Live chain",
            "core": "Chain snapshot",
            "manual": "Manual",
        },
    },
    "views": {
        "label": "Analysis views",
        "payoff": "Payoff",
        "scenarios": "Scenarios",
        "greeks": "Greeks & Surface",
    },
    "presets": {
        "categories": {
            "buying": "Buying",
            "spreads": "Spreads",
            "neutral": "Neutral",
        },
    },
    "chain": {
        "pickerHint": "Click a strike to set the focused leg; + adds a new leg.",
        "pickCall": "Use call at {{strike}}",
        "pickPut": "Use put at {{strike}}",
        "addCall": "Add call at {{strike}}",
        "addPut": "Add put at {{strike}}",
        "colCall": "Call",
        "colStrike": "Strike",
        "colPut": "Put",
        "pickExpiry": "Choose an expiry date to load the option chain.",
    },
}

def merge(target, additions):
    for key, value in additions.items():
        if isinstance(value, dict):
            merge(target.setdefault(key, {}), value)
        else:
            target.setdefault(key, value)

for path in sorted(pathlib.Path("frontend/i18n/locales").glob("*.json")):
    if path.stem == "tsconfig":
        continue
    data = json.loads(path.read_text(encoding="utf-8"))
    options = data.setdefault("options", {})
    merge(options, NEW)
    if path.stem == "en":
        options["subtitle"] = (
            "Strategy builder, option chain strike picker, expiry payoff, "
            "scenario matrix and portfolio Greeks for NSE F&O."
        )
        options["chain"]["title"] = "Option Chain"
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
PY
```

(Non-English locales receive the English strings; the parity tests check keys and `{{variables}}`, which now match. Translators can refine later.)

- [ ] **Step 4: Run the i18n tests to verify they pass**

Run:
```bash
cd vibe-trading && npx vitest run frontend/i18n/__tests__/i18n.test.ts
```
Expected: PASS (locale parity, interpolation parity, workspace keys).

- [ ] **Step 5: Commit**

```bash
git add vibe-trading/frontend/i18n/locales vibe-trading/frontend/i18n/__tests__/i18n.test.ts
git commit -m "feat(i18n): add Options Lab workspace keys to all locales"
```

---

### Task 5: `MarketContextBar` component

**Files:**
- Create: `vibe-trading/frontend/components/options/MarketContextBar.tsx`
- Create: `vibe-trading/frontend/components/options/__tests__/MarketContextBar.test.tsx`

**Interfaces:**
- Consumes: i18n keys from Task 4.
- Produces:
  - `export type MarketSource = "live" | "core" | "manual";`
  - `export function MarketContextBar(props: Props)` with props `{ underlying: string; expiryDate: string; spot: number; expiryDays: number; source: MarketSource; manual: boolean; loading: boolean; error: string | null; onLoad: (underlying: string) => void; onExpiryChange: (expiryDate: string) => void; onSpotChange: (spot: number) => void; onExpiryDaysChange: (days: number) => void }`.

- [ ] **Step 1: Write the failing test**

Create `vibe-trading/frontend/components/options/__tests__/MarketContextBar.test.tsx`:

```tsx
import { fireEvent, render, screen } from "@testing-library/react";
import { MarketContextBar } from "../MarketContextBar";

const { t } = vi.hoisted(() => ({ t: (key: string) => key }));
vi.mock("react-i18next", () => ({ useTranslation: () => ({ t }) }));

function props(overrides: Partial<Parameters<typeof MarketContextBar>[0]> = {}) {
  return {
    underlying: "NIFTY",
    expiryDate: "2026-12-24",
    spot: 25000,
    expiryDays: 6,
    source: "live" as const,
    manual: false,
    loading: false,
    error: null as string | null,
    onLoad: vi.fn(),
    onExpiryChange: vi.fn(),
    onSpotChange: vi.fn(),
    onExpiryDaysChange: vi.fn(),
    ...overrides,
  };
}

it("submits the typed underlying upper-cased on Load chain", () => {
  const p = props();
  render(<MarketContextBar {...p} />);
  fireEvent.change(screen.getByLabelText("options.context.underlying"), { target: { value: " banknifty " } });
  fireEvent.click(screen.getByRole("button", { name: "options.context.load" }));
  expect(p.onLoad).toHaveBeenCalledWith("BANKNIFTY");
});

it("locks spot and days to expiry when the chain supplies them", () => {
  render(<MarketContextBar {...props()} />);
  expect(screen.getByLabelText("options.context.spot")).toHaveAttribute("readonly");
  expect(screen.getByLabelText("options.context.daysToExpiry")).toHaveAttribute("readonly");
});

it("lets manual mode edit spot and days to expiry and shows the hint", () => {
  const p = props({ source: "manual", manual: true, spot: 100, expiryDays: 30 });
  render(<MarketContextBar {...p} />);
  const spot = screen.getByLabelText("options.context.spot");
  expect(spot).not.toHaveAttribute("readonly");
  fireEvent.change(spot, { target: { value: "105" } });
  expect(p.onSpotChange).toHaveBeenCalledWith(105);
  fireEvent.change(screen.getByLabelText("options.context.daysToExpiry"), { target: { value: "12" } });
  expect(p.onExpiryDaysChange).toHaveBeenCalledWith(12);
  expect(screen.getByText("options.context.manualHint")).toBeInTheDocument();
});

it("forwards the expiry date, the source badge, loading and errors", () => {
  const p = props({ loading: true, error: "offline", source: "core" });
  render(<MarketContextBar {...p} />);
  fireEvent.change(screen.getByLabelText("options.context.expiry"), { target: { value: "2026-12-31" } });
  expect(p.onExpiryChange).toHaveBeenCalledWith("2026-12-31");
  expect(screen.getByText("options.context.source.core")).toBeInTheDocument();
  expect(screen.getByText("options.context.loading")).toBeInTheDocument();
  expect(screen.getByRole("alert")).toHaveTextContent("offline");
});
```

- [ ] **Step 2: Run the test to verify it fails**

Run:
```bash
cd vibe-trading && npx vitest run frontend/components/options/__tests__/MarketContextBar.test.tsx
```
Expected: FAIL — module `../MarketContextBar` not found.

- [ ] **Step 3: Implement the component**

Create `vibe-trading/frontend/components/options/MarketContextBar.tsx`:

```tsx
import { useEffect, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";

export type MarketSource = "live" | "core" | "manual";

interface Props {
  underlying: string;
  expiryDate: string;
  spot: number;
  expiryDays: number;
  source: MarketSource;
  manual: boolean;
  loading: boolean;
  error: string | null;
  onLoad: (underlying: string) => void;
  onExpiryChange: (expiryDate: string) => void;
  onSpotChange: (spot: number) => void;
  onExpiryDaysChange: (days: number) => void;
}

const INPUT_CLS =
  "rounded-md border border-border/60 bg-background px-2 py-1.5 text-sm tabular-nums outline-none focus:ring-2 focus:ring-primary/40 read-only:opacity-70";

export function MarketContextBar({
  underlying, expiryDate, spot, expiryDays, source, manual, loading, error,
  onLoad, onExpiryChange, onSpotChange, onExpiryDaysChange,
}: Props) {
  const { t } = useTranslation();
  const [underlyingInput, setUnderlyingInput] = useState(underlying);

  useEffect(() => { setUnderlyingInput(underlying); }, [underlying]);

  const submit = (event: FormEvent) => {
    event.preventDefault();
    const next = underlyingInput.trim().toUpperCase();
    if (next) onLoad(next);
  };

  return (
    <section aria-label={t("options.context.label")} className="flex flex-wrap items-end gap-3 rounded-xl border border-border/60 bg-card p-3 shadow-sm">
      <form onSubmit={submit} className="flex items-end gap-2">
        <label className="flex flex-col gap-1 text-[11px] text-muted-foreground">
          {t("options.context.underlying")}
          <input
            className={INPUT_CLS}
            value={underlyingInput}
            onChange={(event) => setUnderlyingInput(event.target.value)}
            aria-label={t("options.context.underlying")}
          />
        </label>
        <button type="submit" disabled={loading} className="rounded-md border px-3 py-1.5 text-sm disabled:opacity-50">
          {t("options.context.load")}
        </button>
      </form>
      <label className="flex flex-col gap-1 text-[11px] text-muted-foreground">
        {t("options.context.expiry")}
        <input
          type="date"
          className={INPUT_CLS}
          value={expiryDate}
          onChange={(event) => onExpiryChange(event.target.value)}
          aria-label={t("options.context.expiry")}
        />
      </label>
      <label className="flex flex-col gap-1 text-[11px] text-muted-foreground">
        {t("options.context.spot")}
        <input
          type="number"
          step="any"
          min={0}
          className={INPUT_CLS}
          value={Number.isFinite(spot) ? spot : ""}
          readOnly={!manual}
          onChange={(event) => onSpotChange(event.target.valueAsNumber)}
          aria-label={t("options.context.spot")}
        />
      </label>
      <label className="flex flex-col gap-1 text-[11px] text-muted-foreground">
        {t("options.context.daysToExpiry")}
        <input
          type="number"
          step={1}
          min={1}
          className={INPUT_CLS}
          value={Number.isFinite(expiryDays) ? expiryDays : ""}
          readOnly={!manual}
          onChange={(event) => onExpiryDaysChange(event.target.valueAsNumber)}
          aria-label={t("options.context.daysToExpiry")}
        />
      </label>
      <span className="rounded bg-muted px-2 py-1 text-xs text-muted-foreground">
        {t(`options.context.source.${source}`)}
      </span>
      {loading && <span role="status" className="text-xs text-muted-foreground">{t("options.context.loading")}</span>}
      {manual && <span className="text-xs text-muted-foreground">{t("options.context.manualHint")}</span>}
      {error && <span role="alert" className="text-xs text-danger">{error}</span>}
    </section>
  );
}
```

- [ ] **Step 4: Run the test to verify it passes**

Run:
```bash
cd vibe-trading && npx vitest run frontend/components/options/__tests__/MarketContextBar.test.tsx
```
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add vibe-trading/frontend/components/options/MarketContextBar.tsx vibe-trading/frontend/components/options/__tests__/MarketContextBar.test.tsx
git commit -m "feat(options): add the market context bar component"
```

---

### Task 6: `OptionChainPicker` component

**Files:**
- Create: `vibe-trading/frontend/components/options/OptionChainPicker.tsx`
- Create: `vibe-trading/frontend/components/options/__tests__/OptionChainPicker.test.tsx`

**Interfaces:**
- Consumes: `OptionLeg`, `OptionsChainData`, `OptionsContractRow`, `ivLabel` from `@/lib/options`; i18n keys from Task 4.
- Produces:
  - `export interface ChainPick { option_type: "call" | "put"; strike: number; premium?: number }`
  - `export function OptionChainPicker(props: Props)` with props `{ chain: OptionsChainData | null; loading: boolean; error: string | null; showAll: boolean; focusedLeg: OptionLeg | null; onPick: (pick: ChainPick) => void; onAddLeg: (pick: ChainPick) => void; onToggleShowAll: () => void }`.

- [ ] **Step 1: Write the failing test**

Create `vibe-trading/frontend/components/options/__tests__/OptionChainPicker.test.tsx`:

```tsx
import { fireEvent, render, screen } from "@testing-library/react";
import type { OptionsChainData, OptionsContractRow } from "@/lib/options";
import { OptionChainPicker } from "../OptionChainPicker";

const { t } = vi.hoisted(() => ({
  t: (key: string, vars?: Record<string, unknown>) =>
    vars && vars.strike !== undefined ? `${key}:${vars.strike}` : key,
}));
vi.mock("react-i18next", () => ({ useTranslation: () => ({ t }) }));

function contract(strike: number, side: "call" | "put"): OptionsContractRow {
  return {
    contract_symbol: `${side}-${strike}`,
    strike,
    last_price: side === "call" ? 120.5 : 95,
    bid: null,
    ask: null,
    volume: null,
    open_interest: null,
    implied_volatility: 0.14,
    delta: side === "call" ? 0.55 : -0.45,
    in_the_money: false,
    expiration: 0,
  };
}

function chain(strikes: number[], atm: number | null): OptionsChainData {
  return {
    ticker: "NIFTY",
    underlying_price: 100,
    atm_strike: atm,
    expiration: 0,
    expirations: [],
    calls_count: strikes.length,
    puts_count: strikes.length,
    calls: strikes.map((strike) => contract(strike, "call")),
    puts: strikes.map((strike) => contract(strike, "put")),
  };
}

const noop = () => {};

function renderPicker(overrides: Partial<Parameters<typeof OptionChainPicker>[0]> = {}) {
  return render(
    <OptionChainPicker
      chain={chain([90, 100, 110], 100)}
      loading={false}
      error={null}
      showAll={false}
      focusedLeg={null}
      onPick={noop}
      onAddLeg={noop}
      onToggleShowAll={noop}
      {...overrides}
    />,
  );
}

it("merges calls and puts by strike and marks the server ATM strike", () => {
  renderPicker();
  expect(screen.getAllByRole("row")).toHaveLength(4);
  expect(screen.getByText("options.chain.atm").closest("td")).toHaveTextContent("100");
});

it("does not invent an ATM badge when the server sends none", () => {
  renderPicker({ chain: chain([90, 100, 110], null) });
  expect(screen.queryByText("options.chain.atm")).not.toBeInTheDocument();
});

it("picks strike, side and premium from the clicked chain cell and adds via +", () => {
  const onPick = vi.fn();
  const onAddLeg = vi.fn();
  renderPicker({ chain: chain([100], 100), onPick, onAddLeg });
  fireEvent.click(screen.getByRole("button", { name: "options.chain.pickCall:100" }));
  expect(onPick).toHaveBeenCalledWith({ option_type: "call", strike: 100, premium: 120.5 });
  fireEvent.click(screen.getByRole("button", { name: "options.chain.pickPut:100" }));
  expect(onPick).toHaveBeenLastCalledWith({ option_type: "put", strike: 100, premium: 95 });
  fireEvent.click(screen.getByRole("button", { name: "options.chain.addPut:100" }));
  expect(onAddLeg).toHaveBeenCalledWith({ option_type: "put", strike: 100, premium: 95 });
});

it("keeps a seven-strike window around the ATM unless show-all is on", () => {
  const strikes = [70, 80, 90, 100, 110, 120, 130, 140, 150, 160];
  const { rerender } = renderPicker({ chain: chain(strikes, 110) });
  expect(screen.getAllByRole("row")).toHaveLength(8);
  expect(screen.getByRole("button", { name: "options.chain.pickCall:80" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "options.chain.pickCall:70" })).not.toBeInTheDocument();
  rerender(
    <OptionChainPicker
      chain={chain(strikes, 110)}
      loading={false}
      error={null}
      showAll
      focusedLeg={null}
      onPick={noop}
      onAddLeg={noop}
      onToggleShowAll={noop}
    />,
  );
  expect(screen.getAllByRole("row")).toHaveLength(11);
});

it("shows the expiry hint, the no-data message and the error verbatim", () => {
  const { rerender } = renderPicker({ chain: null });
  expect(screen.getByText("options.chain.pickExpiry")).toBeInTheDocument();
  rerender(
    <OptionChainPicker chain={chain([], null)} loading={false} error={null} showAll={false}
      focusedLeg={null} onPick={noop} onAddLeg={noop} onToggleShowAll={noop} />,
  );
  expect(screen.getByText("options.chain.noData")).toBeInTheDocument();
  rerender(
    <OptionChainPicker chain={null} loading={false} error="offline" showAll={false}
      focusedLeg={null} onPick={noop} onAddLeg={noop} onToggleShowAll={noop} />,
  );
  expect(screen.getByRole("alert")).toHaveTextContent("offline");
});
```

- [ ] **Step 2: Run the test to verify it fails**

Run:
```bash
cd vibe-trading && npx vitest run frontend/components/options/__tests__/OptionChainPicker.test.tsx
```
Expected: FAIL — module `../OptionChainPicker` not found.

- [ ] **Step 3: Implement the component**

Create `vibe-trading/frontend/components/options/OptionChainPicker.tsx`:

```tsx
import { useMemo } from "react";
import { useTranslation } from "react-i18next";
import { cn } from "@/lib/utils";
import { ivLabel, type OptionLeg, type OptionsChainData, type OptionsContractRow } from "@/lib/options";

export interface ChainPick {
  option_type: "call" | "put";
  strike: number;
  premium?: number;
}

interface Props {
  chain: OptionsChainData | null;
  loading: boolean;
  error: string | null;
  showAll: boolean;
  focusedLeg: OptionLeg | null;
  onPick: (pick: ChainPick) => void;
  onAddLeg: (pick: ChainPick) => void;
  onToggleShowAll: () => void;
}

const NEAR_ATM_ROWS = 7;

function fmtPrice(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return "—";
  return value.toLocaleString(undefined, { maximumFractionDigits: 2 });
}

function fmtIv(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return "—";
  return ivLabel(value);
}

function fmtDelta(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return "—";
  return value.toFixed(2);
}

function pickFrom(row: OptionsContractRow, optionType: "call" | "put"): ChainPick {
  return row.last_price == null
    ? { option_type: optionType, strike: row.strike }
    : { option_type: optionType, strike: row.strike, premium: row.last_price };
}

interface LadderRow {
  strike: number;
  call: OptionsContractRow | null;
  put: OptionsContractRow | null;
}

export function OptionChainPicker({ chain, loading, error, showAll, focusedLeg, onPick, onAddLeg, onToggleShowAll }: Props) {
  const { t } = useTranslation();

  const rows = useMemo<LadderRow[]>(() => {
    const byStrike = new Map<number, LadderRow>();
    for (const row of chain?.calls ?? []) {
      const entry = byStrike.get(row.strike) ?? { strike: row.strike, call: null, put: null };
      entry.call = row;
      byStrike.set(row.strike, entry);
    }
    for (const row of chain?.puts ?? []) {
      const entry = byStrike.get(row.strike) ?? { strike: row.strike, call: null, put: null };
      entry.put = row;
      byStrike.set(row.strike, entry);
    }
    return [...byStrike.values()].sort((a, b) => a.strike - b.strike);
  }, [chain]);

  const atmStrike =
    chain?.atm_strike != null && Number.isFinite(chain.atm_strike) && chain.atm_strike > 0
      ? chain.atm_strike
      : null;

  const visible = useMemo(() => {
    if (showAll || atmStrike === null || rows.length <= NEAR_ATM_ROWS) return rows;
    const atmIndex = rows.reduce(
      (best, row, index) =>
        Math.abs(row.strike - atmStrike) < Math.abs(rows[best].strike - atmStrike) ? index : best,
      0,
    );
    const half = Math.floor(NEAR_ATM_ROWS / 2);
    const start = Math.max(0, Math.min(atmIndex - half, rows.length - NEAR_ATM_ROWS));
    return rows.slice(start, start + NEAR_ATM_ROWS);
  }, [rows, showAll, atmStrike]);

  const sideCell = (row: LadderRow, side: "call" | "put") => {
    const data = side === "call" ? row.call : row.put;
    if (!data) return <span className="text-muted-foreground">—</span>;
    const pick = pickFrom(data, side);
    const pickLabel = t(side === "call" ? "options.chain.pickCall" : "options.chain.pickPut", { strike: row.strike });
    const addLabel = t(side === "call" ? "options.chain.addCall" : "options.chain.addPut", { strike: row.strike });
    return (
      <div className={cn("flex items-center gap-1", side === "put" && "justify-end")}>
        {side === "call" && (
          <button type="button" aria-label={addLabel} onClick={() => onAddLeg(pick)}
            className="rounded border px-1 text-xs text-muted-foreground hover:text-foreground">+</button>
        )}
        <button type="button" aria-label={pickLabel} onClick={() => onPick(pick)}
          className={cn("rounded px-1.5 py-1 hover:bg-muted/60", side === "call" ? "text-start" : "text-end")}>
          <span className="block tabular-nums">{fmtPrice(data.last_price)}</span>
          <span className="block text-[10px] text-muted-foreground">
            IV {fmtIv(data.implied_volatility)} · Δ {fmtDelta(data.delta)}
          </span>
        </button>
        {side === "put" && (
          <button type="button" aria-label={addLabel} onClick={() => onAddLeg(pick)}
            className="rounded border px-1 text-xs text-muted-foreground hover:text-foreground">+</button>
        )}
      </div>
    );
  };

  return (
    <section aria-label={t("options.chain.title")} className="rounded-xl border border-border/60 bg-card p-4 shadow-sm">
      <div className="mb-2 flex items-center justify-between gap-2">
        <h2 className="text-sm font-semibold">{t("options.chain.title")}</h2>
        {chain && (
          <button type="button" className="text-xs text-primary underline" onClick={onToggleShowAll}>
            {t(showAll ? "analysis.nearAtm" : "analysis.allStrikes")}
          </button>
        )}
      </div>
      <p className="mb-2 text-xs text-muted-foreground">{t("options.chain.pickerHint")}</p>
      {error && (
        <p role="alert" className="mb-2 rounded border border-danger/30 bg-danger/5 p-2 text-xs text-danger">
          {error}
        </p>
      )}
      {loading && <p role="status" className="text-xs text-muted-foreground">{t("options.chain.loading")}</p>}
      {!loading && !chain && !error && (
        <p className="text-sm text-muted-foreground">{t("options.chain.pickExpiry")}</p>
      )}
      {chain && rows.length === 0 && !loading && (
        <p className="text-sm text-muted-foreground">{t("options.chain.noData")}</p>
      )}
      {chain && visible.length > 0 && (
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="text-xs text-muted-foreground">
                <th className="pb-1.5 text-start font-medium">{t("options.chain.colCall")}</th>
                <th className="pb-1.5 text-center font-medium">{t("options.chain.colStrike")}</th>
                <th className="pb-1.5 text-end font-medium">{t("options.chain.colPut")}</th>
              </tr>
            </thead>
            <tbody>
              {visible.map((row) => (
                <tr key={row.strike}
                  className={cn("border-t border-border/40", focusedLeg?.strike === row.strike && "bg-primary/10")}>
                  <td className="py-1">{sideCell(row, "call")}</td>
                  <td className="px-1 py-1 text-center tabular-nums">
                    {fmtPrice(row.strike)}
                    {atmStrike === row.strike && (
                      <span className="ms-1 rounded bg-primary/15 px-1 py-0.5 text-[10px] text-primary">
                        {t("options.chain.atm")}
                      </span>
                    )}
                  </td>
                  <td className="py-1">{sideCell(row, "put")}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
```

Note: no arithmetic on wire fields — IV formatting goes through `ivLabel` (in the lint-exempt `lib/options.ts`); the ATM window computation in `OptionChainPicker.tsx` uses `Math.abs` on `row.strike`, so **also add** an entry to `vibe-trading/frontend/lint-ui.config.json` `exceptions` mirroring the old chain-table exception:

```json
    {
      "file": "frontend/components/options/OptionChainPicker.tsx",
      "reason": "nearest-strike row selection/truncation around the server ATM strike (ordering only)"
    },
```

- [ ] **Step 4: Run the tests and lint to verify they pass**

Run:
```bash
cd vibe-trading && npx vitest run frontend/components/options/__tests__/OptionChainPicker.test.tsx && node frontend/lint-ui.mjs
```
Expected: PASS and `lint-ui: clean`.

- [ ] **Step 5: Commit**

```bash
git add vibe-trading/frontend/components/options/OptionChainPicker.tsx vibe-trading/frontend/components/options/__tests__/OptionChainPicker.test.tsx vibe-trading/frontend/lint-ui.config.json
git commit -m "feat(options): add the controlled option chain strike picker"
```

---

### Task 7: `StrategyBuilder` — grouped presets, focused leg, assumptions fold, no duplicate market inputs

**Files:**
- Modify: `vibe-trading/frontend/components/options/StrategyBuilder.tsx`
- Modify: `vibe-trading/frontend/components/options/__tests__/StrategyBuilder.test.tsx`

**Interfaces:**
- Consumes: `PRESET_CATEGORIES` from `@/lib/options` (Task 2); i18n `options.presets.categories.*` (Task 4).
- Produces: `StrategyBuilder` props gain optional `focusedLeg?: number | null` and `onFocusLeg?: (index: number) => void`; spot, days-to-expiry, volatility and expiry-spots inputs are removed from this component (spot/days live in `MarketContextBar`; volatility moves into the assumptions fold; expiry spots move to the Scenarios tab in Task 8).

- [ ] **Step 1: Write the failing tests**

Append to `vibe-trading/frontend/components/options/__tests__/StrategyBuilder.test.tsx`:

```tsx
it("groups preset chips by strategy category", () => {
  render(<Builder />);
  expect(screen.getByText("Buying")).toBeInTheDocument();
  expect(screen.getByText("Spreads")).toBeInTheDocument();
  expect(screen.getByText("Neutral")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Bull Put Spread" })).toBeInTheDocument();
});

it("reports the focused leg when a legs-table strike field is focused", () => {
  const onFocusLeg = vi.fn();
  render(
    <StrategyBuilder
      legs={[{ option_type: "call", strike: 100, qty: 1 }]}
      params={DEFAULT_PARAMS}
      activePresetId={null}
      focusedLeg={null}
      onFocusLeg={onFocusLeg}
      onApplyPreset={() => {}}
      onLegsChange={() => {}}
      onParamsChange={() => {}}
    />,
  );
  fireEvent.focus(screen.getByLabelText("Strike 1"));
  expect(onFocusLeg).toHaveBeenCalledWith(0);
});

it("keeps spot and days-to-expiry out of the builder and volatility inside assumptions", () => {
  render(<Builder />);
  expect(screen.queryByLabelText("Entry spot")).not.toBeInTheDocument();
  expect(screen.queryByLabelText("Days to expiry")).not.toBeInTheDocument();
  expect(screen.queryByLabelText("Expiry prices (optional, comma-separated)")).not.toBeInTheDocument();
  expect(screen.getByLabelText("Volatility (%)")).toBeInTheDocument();
});
```

- [ ] **Step 2: Run the test to verify it fails**

Run:
```bash
cd vibe-trading && npx vitest run frontend/components/options/__tests__/StrategyBuilder.test.tsx
```
Expected: FAIL — no category headings; no `focusedLeg`/`onFocusLeg` props; spot/days inputs still present.

- [ ] **Step 3: Update `StrategyBuilder.tsx`**

1. Import `PRESET_CATEGORIES`:

```ts
import {
  buildPayoffRequest,
  MAX_OPTION_LEGS,
  PRESET_CATEGORIES,
  STRATEGY_PRESETS,
  type OptionLeg,
  type OptionsLabParams,
} from "@/lib/options";
```

2. Props interface add the two optional props and destructure them:

```ts
interface Props {
  legs: OptionLeg[];
  params: OptionsLabParams;
  activePresetId: string | null;
  focusedLeg?: number | null;
  onFocusLeg?: (index: number) => void;
  onApplyPreset: (presetId: string) => void;
  onLegsChange: (legs: OptionLeg[]) => void;
  onParamsChange: (params: OptionsLabParams) => void;
}
```

```tsx
export function StrategyBuilder({
  legs, params, activePresetId, focusedLeg, onFocusLeg, onApplyPreset, onLegsChange, onParamsChange,
}: Props) {
```

3. Replace the preset chip block (the `options.presets.label` heading + single `flex flex-wrap` of `STRATEGY_PRESETS.map`) with grouped chips:

```tsx
      <div className="mb-1 text-xs font-medium text-muted-foreground">{t("options.presets.label")}</div>
      {PRESET_CATEGORIES.map((category) => (
        <div key={category} className="mb-2">
          <div className="mb-1 text-[10px] uppercase tracking-wide text-muted-foreground/70">
            {t(`options.presets.categories.${category}`)}
          </div>
          <div className="flex flex-wrap gap-1.5">
            {STRATEGY_PRESETS.filter((preset) => preset.category === category).map((preset) => (
              <button
                key={preset.id}
                type="button"
                onClick={() => onApplyPreset(preset.id)}
                className={cn(
                  "rounded border px-2.5 py-1 text-xs transition-colors",
                  activePresetId === preset.id
                    ? "border-primary bg-primary text-primary-foreground"
                    : "border-muted-foreground/30 text-muted-foreground hover:border-primary hover:text-foreground",
                )}
              >
                {t(preset.nameKey as never)}
              </button>
            ))}
          </div>
        </div>
      ))}
```

4. Legs table row: highlight the focused leg and report focus:

```tsx
              <tr
                key={i}
                onClick={() => onFocusLeg?.(i)}
                className={cn("border-t border-border/40", focusedLeg === i && "bg-primary/10")}
              >
```

and on the strike `<input>` add `onFocus={() => onFocusLeg?.(i)}` after `aria-label={...}`.

5. Replace everything from `{/* Parameters */}` through the end of the `expiry-spots` input block (before `{!inputsValid && (`) with one assumptions fold that keeps only model assumptions:

```tsx
      {/* Assumptions: model inputs, not market context (spot/expiry live in the context bar) */}
      <details className="mt-4">
        <summary className="cursor-pointer text-xs text-muted-foreground">{t("analysis.advancedParameters")}</summary>
        <div className="mt-3 grid grid-cols-2 gap-3">
          <div className="flex flex-col gap-1">
            <label htmlFor="option-volatility_pct" className="text-[11px] text-muted-foreground">{t("options.builder.volatility")}</label>
            <input type="number" min={0} step="any" id="option-volatility_pct"
              value={Number.isFinite(params.volatility_pct) ? params.volatility_pct : ""}
              onChange={(e) => setParam({ volatility_pct: parseFloat(e.target.value) })}
              className={cn(INPUT_CLS, "tabular-nums")} />
          </div>
          <div className="flex flex-col gap-1">
            <label htmlFor="option-risk_free_rate_pct" className="text-[11px] text-muted-foreground">{t("options.builder.riskFreeRate")}</label>
            <input type="number" step="any" id="option-risk_free_rate_pct"
              value={Number.isFinite(params.risk_free_rate_pct) ? params.risk_free_rate_pct : ""}
              onChange={(e) => setParam({ risk_free_rate_pct: parseFloat(e.target.value) })}
              className={cn(INPUT_CLS, "tabular-nums")} />
          </div>
          <div className="flex flex-col gap-1">
            <label htmlFor="option-multiplier" className="text-[11px] text-muted-foreground">{t("options.builder.multiplier")}</label>
            <input type="number" min={0} step="any" id="option-multiplier"
              value={Number.isFinite(params.multiplier) ? params.multiplier : ""}
              onChange={(e) => setParam({ multiplier: parseFloat(e.target.value) })}
              className={cn(INPUT_CLS, "tabular-nums")} />
            <span className="text-[10px] text-muted-foreground/70">{t("options.builder.multiplierHint")}</span>
          </div>
          <div className="flex flex-col gap-1">
            <label htmlFor="option-underlying_qty" className="text-[11px] text-muted-foreground">{t("options.builder.underlyingQty")}</label>
            <input type="number" step="any" id="option-underlying_qty"
              value={Number.isFinite(params.underlying_qty ?? 0) ? params.underlying_qty ?? 0 : ""}
              onChange={(e) => setParam({ underlying_qty: parseFloat(e.target.value) })}
              className={cn(INPUT_CLS, "tabular-nums")} />
            <span className="text-[10px] text-muted-foreground/70">{t("options.builder.underlyingQtyHint")}</span>
          </div>
          <div className="flex flex-col gap-1">
            <label htmlFor="option-commission_rate_pct" className="text-[11px] text-muted-foreground">{t("options.builder.commissionRate")}</label>
            <input type="number" min={0} step="any" id="option-commission_rate_pct"
              value={Number.isFinite(params.commission_rate_pct) ? params.commission_rate_pct : ""}
              onChange={(e) => setParam({ commission_rate_pct: parseFloat(e.target.value) })}
              className={cn(INPUT_CLS, "tabular-nums")} />
          </div>
        </div>
      </details>
```

Also remove the now-unused `async`? No async here. Leave `inputsValid` warning block unchanged.

- [ ] **Step 4: Run the tests to verify they pass**

Run:
```bash
cd vibe-trading && npx vitest run frontend/components/options/__tests__/StrategyBuilder.test.tsx
```
Expected: PASS (old qty/leg tests + new tests).

- [ ] **Step 5: Commit**

```bash
git add vibe-trading/frontend/components/options/StrategyBuilder.tsx vibe-trading/frontend/components/options/__tests__/StrategyBuilder.test.tsx
git commit -m "feat(options): group presets, track focused leg, trim market inputs from builder"
```

---

### Task 8: `OptionsLab` — one workspace (context bar, chain fetch, picker, result tabs); delete the old chain table

**Files:**
- Modify: `vibe-trading/frontend/pages/OptionsLab.tsx`
- Modify: `vibe-trading/frontend/pages/__tests__/OptionsLab.test.tsx`
- Delete: `vibe-trading/frontend/components/options/OptionsChainTable.tsx`
- Delete: `vibe-trading/frontend/components/options/__tests__/OptionsChainTable.test.tsx`
- Delete: `vibe-trading/frontend/components/options/__tests__/OptionsChainLanguage.test.tsx`
- Modify: `vibe-trading/frontend/lint-ui.config.json` (remove the deleted file's exception entry)

**Interfaces:**
- Consumes: `MarketContextBar`, `MarketSource` (Task 5); `OptionChainPicker`, `ChainPick` (Task 6); `StrategyBuilder` new props (Task 7); `daysToExpiry`, `isoDateToEpochSeconds`, `MAX_OPTION_LEGS`, `OptionsChainData` (Task 2); mapped `api.getOptionsChain` (Task 3); i18n keys (Task 4).
- Produces: the single `/options` page; all state in one `useAnalysisState("options")` draft with keys `label, alternatives, params, legs, activePresetId, focusedLeg, view, underlying, expiryDate, chain, chainSource, chainError, showAllStrikes, result, resultRequest, updatedAt`.

- [ ] **Step 1: Replace `OptionsLab.test.tsx` with the updated failing tests**

Replace the whole `vibe-trading/frontend/pages/__tests__/OptionsLab.test.tsx` with:

```tsx
import { act, fireEvent, render, screen } from "@testing-library/react";
import { api } from "@/lib/api";
import type { OptionsLabParams, OptionsPayoffResponse } from "@/lib/options";
import { clearAnalysisState } from "@/hooks/useAnalysisState";
import { OptionsLab } from "../OptionsLab";

vi.mock("@/lib/api", () => ({
  api: { analyzeOptionsPayoff: vi.fn(), compareOptionsStrategies: vi.fn(), getOptionsChain: vi.fn() },
}));
vi.mock("@/components/options/StrategyBuilder", () => ({
  StrategyBuilder: ({ params, onParamsChange }: { params: OptionsLabParams; onParamsChange: (p: OptionsLabParams) => void }) => (
    <button onClick={() => onParamsChange({ ...params, entry_spot: params.entry_spot + 10 })}>Edit spot</button>
  ),
}));
vi.mock("@/components/options/OptionChainPicker", () => ({ OptionChainPicker: () => <div>chain picker</div> }));
vi.mock("@/components/options/GreeksCards", () => ({ GreeksCards: () => null }));
vi.mock("@/components/charts/OptionsScenarioMatrix", () => ({ OptionsScenarioMatrix: () => null }));
vi.mock("@/components/options/VolatilitySurfaceGrid", () => ({ VolatilitySurfaceGrid: () => <div>surface tool</div> }));
vi.mock("@/components/charts/OptionsPayoffChart", () => ({
  OptionsPayoffChart: ({ entrySpot, curve, comparisonCurves }: { entrySpot: number; curve: { pnl: number[] }; comparisonCurves?: Array<{ label: string }> }) => (
    <>
      <div data-testid="payoff">{entrySpot}:{curve.pnl.join(",")}</div>
      <div data-testid="comparison-curves">{comparisonCurves?.map((entry) => entry.label).join(",")}</div>
    </>
  ),
}));

const output: OptionsPayoffResponse = {
  status: "ok", inputs: {},
  summary: {
    net_premium: 10, entry_commission: 0, entry_cost: 10, entry_side: "debit",
    breakevens: [110], breakeven_intervals: [], max_profit: null, max_loss: -10,
    profit_unbounded: true, loss_unbounded: false,
  },
  greeks: { delta: 0, gamma: 0, theta: 0, vega: 0, rho: 0 },
  expiry_curve: { spot: [100], pnl: [7] },
  scenario_grid: { iv_values: [], spot: [], pnl: [] },
  limitations: [],
};
const expiryEpoch = Date.UTC(2026, 11, 24) / 1000;
const chainResponse = {
  ok: true, market: "IN", source: "core",
  data: {
    ticker: "NIFTY", underlying_price: 25000, atm_strike: 25000,
    expiration: expiryEpoch, expirations: [expiryEpoch],
    calls_count: 0, puts_count: 0, calls: [], puts: [],
  },
};

beforeEach(() => {
  clearAnalysisState("options");
  vi.clearAllMocks();
  vi.useFakeTimers();
});
afterEach(() => vi.useRealTimers());

async function tick() {
  await act(async () => { await vi.advanceTimersByTimeAsync(260); });
}
async function flush() {
  await act(async () => { await vi.advanceTimersByTimeAsync(0); });
}

it("aborts the previous request immediately on edit, even before the debounce starts", async () => {
  let resolve!: (r: OptionsPayoffResponse) => void;
  vi.mocked(api.analyzeOptionsPayoff).mockReturnValueOnce(new Promise((r) => { resolve = r; }));
  vi.mocked(api.analyzeOptionsPayoff).mockResolvedValueOnce(output);
  render(<OptionsLab />); await tick();
  const signal = vi.mocked(api.analyzeOptionsPayoff).mock.calls[0][1] as AbortSignal;
  fireEvent.click(screen.getByText("Edit spot")); expect(signal.aborted).toBe(true);
  await act(async () => resolve({ ...output, expiry_curve: { spot: [100], pnl: [999] } }));
  expect(screen.getByTestId("payoff")).not.toHaveTextContent("999");
  await tick(); expect(screen.getByTestId("payoff")).toHaveTextContent("110:7");
});

it("keeps old chart parameters consistent and restores completed results without refetching", async () => {
  vi.mocked(api.analyzeOptionsPayoff).mockResolvedValue(output);
  const page = render(<OptionsLab />); await tick();
  fireEvent.click(screen.getByText("Edit spot"));
  expect(screen.getByTestId("payoff")).toHaveTextContent("100:7");
  expect(screen.getByText("Showing the previous parameters’ result")).toBeInTheDocument();
  await tick(); page.unmount(); render(<OptionsLab />); await tick();
  expect(screen.getByTestId("payoff")).toHaveTextContent("110:7");
  expect(api.analyzeOptionsPayoff).toHaveBeenCalledTimes(2);
});

it("exports the completed request snapshot after parameters change", async () => {
  vi.mocked(api.analyzeOptionsPayoff).mockResolvedValue(output);
  const createObjectURL = vi.fn(() => "blob:options-export");
  const revokeObjectURL = vi.fn();
  Object.defineProperty(URL, "createObjectURL", { configurable: true, value: createObjectURL });
  Object.defineProperty(URL, "revokeObjectURL", { configurable: true, value: revokeObjectURL });
  const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  render(<OptionsLab />); await tick();
  fireEvent.click(screen.getByText("Edit spot"));

  fireEvent.click(screen.getByRole("button", { name: "Export JSON" }));
  const jsonBlob = createObjectURL.mock.calls[0][0] as Blob;
  const exported = JSON.parse(await jsonBlob.text());
  expect(exported.request.entry_spot).toBe(100);
  expect(exported.result).toEqual(output);

  fireEvent.click(screen.getByRole("button", { name: "Export CSV" }));
  const csvBlob = createObjectURL.mock.calls[1][0] as Blob;
  expect(await csvBlob.text()).toContain("expiry,,100,7");
  expect(click).toHaveBeenCalledTimes(2);
  expect(revokeObjectURL).toHaveBeenCalledWith("blob:options-export");
  click.mockRestore();
});

it("sends saved legs with the current strategy and displays server comparisons", async () => {
  vi.mocked(api.analyzeOptionsPayoff).mockResolvedValue({
    ...output,
    comparisons: [{
      left_label: "Strategy 1", right_label: "Current strategy", status: "ok",
      metrics: { max_profit_return: { left_decimal: 0.21, right_decimal: 0.18, relation: "higher", difference_percentage_points: 3 } },
    }],
  });
  render(<OptionsLab />); await tick();
  fireEvent.click(screen.getByText("Save legs for comparison")); await tick();
  const sent = vi.mocked(api.analyzeOptionsPayoff).mock.lastCall![0];
  expect(sent.alternatives).toEqual([{ label: "Strategy 1", legs: sent.legs }]);
  expect(screen.getByText("Higher · 3.00")).toBeInTheDocument();
  fireEvent.click(screen.getByText("Edit spot")); await tick();
  const updated = vi.mocked(api.analyzeOptionsPayoff).mock.lastCall![0];
  expect(updated.entry_spot).toBe(110);
  expect(updated.alternatives).toEqual(sent.alternatives);
});

it("passes backend alternative curves into the shared payoff chart", async () => {
  vi.mocked(api.analyzeOptionsPayoff).mockResolvedValue({
    ...output,
    alternatives: [{ ...output, label: "Strategy 1", expiry_curve: { spot: [100, 120], pnl: [5, 15] } }],
  });
  render(<OptionsLab />); await tick();
  expect(screen.getByTestId("comparison-curves")).toHaveTextContent("Strategy 1");
});

it("keeps scenario comparison on the completed request while the builder changes", async () => {
  vi.mocked(api.analyzeOptionsPayoff).mockResolvedValue(output);
  vi.mocked(api.compareOptionsStrategies).mockReturnValue(new Promise(() => {}));
  render(<OptionsLab />); await tick();
  fireEvent.click(screen.getByText("Save legs for comparison")); await tick();
  fireEvent.click(screen.getByRole("tab", { name: "Scenarios" }));
  fireEvent.click(screen.getByRole("button", { name: /Spot x IV Scenario Matrix/ }));
  await act(async () => {});
  expect(api.compareOptionsStrategies).toHaveBeenCalledTimes(1);
  expect(vi.mocked(api.compareOptionsStrategies).mock.calls[0][0].entry_spot).toBe(100);

  fireEvent.click(screen.getByText("Edit spot")); await tick();
  expect(api.compareOptionsStrategies).toHaveBeenCalledTimes(2);
  expect(vi.mocked(api.compareOptionsStrategies).mock.calls[1][0].entry_spot).toBe(110);
});

it("loads the chain on an expiry date and adopts its server spot and days", async () => {
  vi.setSystemTime(new Date("2026-12-18T09:00:00Z"));
  vi.mocked(api.analyzeOptionsPayoff).mockResolvedValue(output);
  vi.mocked(api.getOptionsChain).mockResolvedValue(chainResponse);
  render(<OptionsLab />); await tick();
  expect(api.getOptionsChain).not.toHaveBeenCalled();

  fireEvent.change(screen.getByLabelText("Expiry"), { target: { value: "2026-12-24" } });
  await flush();
  expect(api.getOptionsChain).toHaveBeenCalledWith("NIFTY", expiryEpoch, undefined, expect.any(AbortSignal));
  await tick();
  const sent = vi.mocked(api.analyzeOptionsPayoff).mock.lastCall![0];
  expect(sent.entry_spot).toBe(25000);
  expect(sent.expiry_days).toBe(6);
  expect(screen.getByLabelText("Spot")).toHaveAttribute("readonly");
  expect(screen.getByLabelText("Spot")).toHaveValue(25000);
  expect(screen.getByLabelText("Days to expiry")).toHaveValue(6);
});

it("aborts a pending chain request when the expiry changes", async () => {
  vi.mocked(api.analyzeOptionsPayoff).mockResolvedValue(output);
  vi.mocked(api.getOptionsChain).mockReturnValue(new Promise(() => {}));
  render(<OptionsLab />); await tick();
  fireEvent.change(screen.getByLabelText("Expiry"), { target: { value: "2026-12-24" } });
  await flush();
  const signal = vi.mocked(api.getOptionsChain).mock.calls[0][3] as AbortSignal;
  fireEvent.change(screen.getByLabelText("Expiry"), { target: { value: "2026-12-31" } });
  expect(signal.aborted).toBe(true);
  await flush();
  expect(api.getOptionsChain).toHaveBeenCalledTimes(2);
});

it("reports a chain error and keeps spot and days editable", async () => {
  vi.mocked(api.analyzeOptionsPayoff).mockResolvedValue(output);
  vi.mocked(api.getOptionsChain).mockResolvedValue({ ok: false, error: "offline" });
  render(<OptionsLab />); await tick();
  fireEvent.change(screen.getByLabelText("Expiry"), { target: { value: "2026-12-24" } });
  await flush();
  expect(screen.getByLabelText("Spot")).not.toHaveAttribute("readonly");
  expect(screen.getAllByText("offline").length).toBeGreaterThan(0);
});

it("shows one analysis view at a time", async () => {
  vi.mocked(api.analyzeOptionsPayoff).mockResolvedValue(output);
  render(<OptionsLab />); await tick();
  expect(screen.getByTestId("payoff")).toBeInTheDocument();
  expect(screen.queryByText("surface tool")).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole("tab", { name: "Greeks & Surface" }));
  expect(screen.getByText("surface tool")).toBeInTheDocument();
  expect(screen.queryByTestId("payoff")).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole("tab", { name: "Scenarios" }));
  expect(screen.getByText("Spot x IV Scenario Matrix")).toBeInTheDocument();
  expect(screen.queryByText("surface tool")).not.toBeInTheDocument();
});
```

- [ ] **Step 2: Run the test to verify it fails**

Run:
```bash
cd vibe-trading && npx vitest run frontend/pages/__tests__/OptionsLab.test.tsx
```
Expected: FAIL — new tests fail: no `Expiry` field, no `getOptionsChain` call, no tabs.

- [ ] **Step 3: Replace `OptionsLab.tsx` with the single-workspace implementation**

Replace the whole `vibe-trading/frontend/pages/OptionsLab.tsx` with:

```tsx
import { useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { CandlestickChart, Download, Loader2 } from "lucide-react";
import { cn } from "@/lib/utils";
import { api } from "@/lib/api";
import {
  buildPayoffRequest,
  buildPresetLegs,
  DEFAULT_PARAMS,
  daysToExpiry,
  isoDateToEpochSeconds,
  MAX_OPTION_LEGS,
  type OptionLeg,
  type OptionsChainData,
  type OptionsPayoffRequest,
  type OptionsPayoffResponse,
  type OptionsLabParams,
  type PayoffAlternative,
} from "@/lib/options";
import { StrategyBuilder } from "@/components/options/StrategyBuilder";
import { PayoffComparisons } from "@/components/options/PayoffComparisons";
import { StrategyScenarioComparison } from "@/components/options/StrategyScenarioComparison";
import { GreeksCards } from "@/components/options/GreeksCards";
import { MarketContextBar, type MarketSource } from "@/components/options/MarketContextBar";
import { OptionChainPicker, type ChainPick } from "@/components/options/OptionChainPicker";
import { OptionsPayoffChart } from "@/components/charts/OptionsPayoffChart";
import { OptionsScenarioMatrix } from "@/components/charts/OptionsScenarioMatrix";
import { VolatilitySurfaceGrid } from "@/components/options/VolatilitySurfaceGrid";
import { useAnalysisState } from "@/hooks/useAnalysisState";
import { buildOptionsAnalysisJson, buildOptionsScenarioCsv } from "@/lib/optionsExport";

const ANALYZE_DEBOUNCE_MS = 250;
type OptionsLabView = "payoff" | "scenarios" | "greeks";
const VIEWS: readonly OptionsLabView[] = ["payoff", "scenarios", "greeks"];

function MetricCard({
  label, value, badge, badgeTone = "neutral", valueTone = "neutral",
}: {
  label: string;
  value: string;
  badge?: string;
  badgeTone?: "debit" | "credit" | "neutral";
  valueTone?: "positive" | "negative" | "neutral";
}) {
  const badgeCls =
    badgeTone === "debit"
      ? "bg-danger/10 text-danger"
      : badgeTone === "credit"
        ? "bg-success/10 text-success"
        : "bg-muted text-muted-foreground";
  const valueCls =
    valueTone === "positive" ? "text-success" : valueTone === "negative" ? "text-danger" : "";
  return (
    <div className="rounded-xl border border-border/60 bg-card p-4 shadow-sm">
      <div className="flex items-center justify-between gap-2">
        <div className="text-xs text-muted-foreground">{label}</div>
        {badge && (
          <span className={cn("rounded px-1.5 py-0.5 text-[10px] font-medium", badgeCls)}>{badge}</span>
        )}
      </div>
      <div className={cn("mt-1 truncate text-sm font-semibold tabular-nums", valueCls)}>{value}</div>
    </div>
  );
}

export function OptionsLab() {
  const { t } = useTranslation();

  const [draft, setDraft] = useAnalysisState("options", {
    label: null as string | null,
    alternatives: null as PayoffAlternative[] | null,
    params: DEFAULT_PARAMS as OptionsLabParams,
    legs: buildPresetLegs("long_call", DEFAULT_PARAMS.entry_spot) ?? [],
    activePresetId: "long_call" as string | null,
    focusedLeg: null as number | null,
    view: "payoff" as OptionsLabView,
    underlying: "NIFTY",
    expiryDate: "",
    chain: null as OptionsChainData | null,
    chainSource: null as "live" | "core" | null,
    chainError: null as string | null,
    showAllStrikes: false,
    result: null as OptionsPayoffResponse | null,
    resultRequest: null as OptionsPayoffRequest | null,
    updatedAt: "",
  });
  const {
    params, legs, activePresetId, focusedLeg: focusedIndex, view, chain, result, resultRequest, updatedAt,
  } = draft;
  const label = draft.label ?? t("options.comparison.current");
  const alternatives = draft.alternatives ?? [];
  const setParams = (params: OptionsLabParams) => setDraft((d) => ({ ...d, params }));
  const [retry, setRetry] = useState(0);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [chainLoading, setChainLoading] = useState(false);
  const [chainNonce, setChainNonce] = useState(0);
  const generation = useRef(0);
  const chainGeneration = useRef(0);

  const req = useMemo(() => {
    const primary = buildPayoffRequest(legs, params);
    return primary ? { ...primary, label, alternatives } : null;
  }, [legs, params, label, alternatives]);
  const signature = req ? JSON.stringify(req) : null;
  const currentSignature = useRef(signature);
  currentSignature.current = signature;
  const fresh = signature !== null && signature === JSON.stringify(resultRequest);
  const comparisonCurves = useMemo(
    () => result?.alternatives?.flatMap((alternative) =>
      alternative.status === "ok" && alternative.expiry_curve
        ? [{ label: alternative.label, curve: alternative.expiry_curve }]
        : [],
    ) ?? [],
    [result?.alternatives],
  );

  // One debounced payoff calculation for every view.
  useEffect(() => {
    const gen = ++generation.current;
    const controller = new AbortController();
    setError(null);
    if (!req || (fresh && retry === 0)) { setLoading(false); return; }
    setLoading(true);
    const timer = setTimeout(async () => {
      try {
        const res = await api.analyzeOptionsPayoff(req, controller.signal);
        if (generation.current === gen && currentSignature.current === signature) {
          setDraft((d) => ({ ...d, result: res, resultRequest: req, updatedAt: new Date().toISOString() }));
        }
      } catch (e) {
        if (!controller.signal.aborted && generation.current === gen) {
          setError(e instanceof Error ? e.message : t("options.errorGeneric"));
        }
      } finally {
        if (generation.current === gen) setLoading(false);
      }
    }, ANALYZE_DEBOUNCE_MS);
    return () => { clearTimeout(timer); generation.current += 1; controller.abort(); };
    // A completed result must not dispatch its own calculation again.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [signature, retry]);

  // Chain fetch: one owner (this page), keyed by underlying + expiry date.
  useEffect(() => {
    const expiry = draft.expiryDate.trim();
    const expiryEpoch = isoDateToEpochSeconds(expiry);
    if (expiryEpoch === null) { setChainLoading(false); return; }
    const gen = ++chainGeneration.current;
    const controller = new AbortController();
    setChainLoading(true);
    setDraft((d) => ({ ...d, chainError: null }));
    api.getOptionsChain(draft.underlying, expiryEpoch, undefined, controller.signal)
      .then((res) => {
        if (chainGeneration.current !== gen) return;
        const data = res.data;
        if (!res.ok || !data) {
          setDraft((d) => ({ ...d, chain: null, chainSource: null, chainError: res.error ?? null }));
          return;
        }
        const days = daysToExpiry(expiry);
        setDraft((d) => ({
          ...d,
          chain: data,
          chainSource: res.source === "live" ? "live" : "core",
          chainError: null,
          params: {
            ...d.params,
            ...(data.underlying_price != null ? { entry_spot: data.underlying_price } : {}),
            ...(days != null ? { expiry_days: days } : {}),
          },
        }));
      })
      .catch((e: unknown) => {
        if (controller.signal.aborted || chainGeneration.current !== gen) return;
        setDraft((d) => ({
          ...d, chain: null, chainSource: null, chainError: e instanceof Error ? e.message : null,
        }));
      })
      .finally(() => { if (chainGeneration.current === gen) setChainLoading(false); });
    return () => { chainGeneration.current += 1; controller.abort(); };
  }, [draft.underlying, draft.expiryDate, chainNonce, setDraft]);

  const loadChain = (underlying: string) => {
    setDraft((d) => ({ ...d, underlying, chainError: null }));
    setChainNonce((n) => n + 1);
  };
  const changeExpiry = (expiryDate: string) => {
    setDraft((d) => ({
      ...d, expiryDate, chain: null, chainSource: null, chainError: null, showAllStrikes: false,
    }));
  };
  const applyPick = (pick: ChainPick, add: boolean) => {
    setDraft((d) => {
      const focused = d.focusedLeg;
      if (add || focused === null || focused < 0 || focused >= d.legs.length) {
        if (d.legs.length >= MAX_OPTION_LEGS) return d;
        const leg: OptionLeg = {
          option_type: pick.option_type, strike: pick.strike, qty: 1,
          ...(pick.premium !== undefined ? { premium: pick.premium } : {}),
        };
        return { ...d, activePresetId: null, legs: [...d.legs, leg], focusedLeg: d.legs.length };
      }
      const next = d.legs.map((leg, index) => (index === focused
        ? {
            option_type: pick.option_type, strike: pick.strike, qty: leg.qty,
            ...(pick.premium !== undefined ? { premium: pick.premium } : {}),
          }
        : leg));
      return { ...d, activePresetId: null, legs: next };
    });
  };

  const applyPreset = (presetId: string) => {
    const presetLegs = buildPresetLegs(presetId, params.entry_spot);
    if (!presetLegs) return;
    setDraft((d) => ({ ...d, activePresetId: presetId, legs: presetLegs, focusedLeg: null }));
  };
  const handleLegsChange = (next: OptionLeg[]) => {
    setDraft((d) => ({ ...d, activePresetId: null, legs: next, focusedLeg: null }));
  };

  const exportSnapshot = (format: "json" | "csv") => {
    if (!result || !resultRequest) return;
    try {
      const json = format === "json";
      const content = json ? buildOptionsAnalysisJson(resultRequest, result) : buildOptionsScenarioCsv(result, resultRequest);
      const blob = new Blob([content], { type: json ? "application/json;charset=utf-8" : "text/csv;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = json ? "options-analysis.json" : "options-scenarios.csv";
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
    } catch (e) {
      setError(e instanceof Error ? e.message : t("options.errorGeneric"));
    }
  };

  const summary = result?.summary ?? null;
  const dash = "–";
  const breakevensText = summary
    ? summary.breakevens.length > 0
      ? summary.breakevens.map((be) => be.toLocaleString()).join(", ")
      : t("options.metrics.none")
    : dash;
  const maxProfitText = summary
    ? summary.profit_unbounded
      ? t("options.metrics.unlimited")
      : summary.max_profit !== null
        ? summary.max_profit.toLocaleString(undefined, { maximumFractionDigits: 2 })
        : t("options.metrics.none")
    : dash;
  const maxLossText = summary
    ? summary.loss_unbounded
      ? t("options.metrics.unlimited")
      : summary.max_loss !== null
        ? summary.max_loss.toLocaleString(undefined, { maximumFractionDigits: 2 })
        : t("options.metrics.none")
    : dash;

  const manual = chain === null || chain.underlying_price == null;
  const source: MarketSource = chain === null ? "manual" : (draft.chainSource ?? "core");
  const focusedLeg = focusedIndex !== null ? legs[focusedIndex] ?? null : null;

  return (
    <div className="flex w-full flex-col gap-4 p-6">
      {/* Header */}
      <div>
        <div className="flex items-center gap-3">
          <CandlestickChart className="h-6 w-6 text-primary" />
          <h1 className="text-2xl font-bold">{t("options.title")}</h1>
        </div>
        <p className="mt-1 text-sm text-muted-foreground">{t("options.subtitle")}</p>
      </div>

      <MarketContextBar
        underlying={draft.underlying}
        expiryDate={draft.expiryDate}
        spot={params.entry_spot}
        expiryDays={params.expiry_days}
        source={source}
        manual={manual}
        loading={chainLoading}
        error={draft.chainError}
        onLoad={loadChain}
        onExpiryChange={changeExpiry}
        onSpotChange={(entry_spot) => setParams({ ...params, entry_spot })}
        onExpiryDaysChange={(expiry_days) => setParams({ ...params, expiry_days })}
      />

      {/* Builder + results */}
      <div role="status" aria-live="polite" className="rounded-lg border bg-card px-3 py-2 text-sm">
        {!req ? t("analysis.invalid") : loading ? t("analysis.updating") : error ? t("analysis.failed") : fresh ? t("analysis.updated") : t("analysis.editing")}
        {result && !fresh && <span className="ms-2 text-warning">{t("analysis.previousResult")}</span>}
        {updatedAt && <span className="ms-2 text-xs text-muted-foreground">{t("analysis.lastComputed", { time: new Date(updatedAt).toLocaleTimeString() })}</span>}
      </div>

      <div className="grid gap-4 xl:grid-cols-[minmax(26rem,2fr)_minmax(0,3fr)]">
        <div className="flex min-w-0 flex-col gap-4">
          <StrategyBuilder
            legs={legs}
            params={params}
            activePresetId={activePresetId}
            focusedLeg={focusedIndex}
            onFocusLeg={(index) => setDraft((d) => ({ ...d, focusedLeg: index }))}
            onApplyPreset={applyPreset}
            onLegsChange={handleLegsChange}
            onParamsChange={setParams}
          />
          {error && (
            <div role="alert" className="flex items-center justify-between rounded border border-danger/30 bg-danger/5 p-3 text-sm text-danger">
              {error}
              <button onClick={() => setRetry((n) => n + 1)}>{t("connection.retry")}</button>
            </div>
          )}
          <OptionChainPicker
            chain={chain}
            loading={chainLoading}
            error={draft.chainError}
            showAll={draft.showAllStrikes}
            focusedLeg={focusedLeg}
            onPick={(pick) => applyPick(pick, false)}
            onAddLeg={(pick) => applyPick(pick, true)}
            onToggleShowAll={() => setDraft((d) => ({ ...d, showAllStrikes: !d.showAllStrikes }))}
          />
        </div>

        <div className="flex min-w-0 flex-col gap-4">
          {/* Key-metrics strip */}
          <div className={cn("grid grid-cols-2 gap-3 2xl:grid-cols-4", (loading || !fresh) && "opacity-60")}>
            <MetricCard
              label={t("options.metrics.entryCost")}
              value={summary ? summary.entry_cost.toLocaleString(undefined, { maximumFractionDigits: 2 }) : dash}
              badge={summary ? t(`options.metrics.${summary.entry_side}`) : undefined}
              badgeTone={summary ? (summary.entry_side === "flat" ? "neutral" : summary.entry_side) : "neutral"}
            />
            <MetricCard label={t("options.metrics.breakevens")} value={breakevensText} />
            <MetricCard
              label={t("options.metrics.maxProfit")}
              value={maxProfitText}
              valueTone={summary && !summary.profit_unbounded && (summary.max_profit ?? 0) > 0 ? "positive" : "neutral"}
            />
            <MetricCard
              label={t("options.metrics.maxLoss")}
              value={maxLossText}
              valueTone={summary && !summary.loss_unbounded && (summary.max_loss ?? 0) < 0 ? "negative" : "neutral"}
            />
          </div>

          <div role="tablist" aria-label={t("options.views.label")} className="flex gap-1 border-b border-border/60">
            {VIEWS.map((viewId) => (
              <button
                key={viewId}
                type="button"
                role="tab"
                aria-selected={view === viewId}
                onClick={() => setDraft((d) => ({ ...d, view: viewId }))}
                className={cn(
                  "rounded-t-md px-3 py-1.5 text-sm transition-colors",
                  view === viewId
                    ? "border-b-2 border-primary font-medium text-foreground"
                    : "text-muted-foreground hover:text-foreground",
                )}
              >
                {t(`options.views.${viewId}`)}
              </button>
            ))}
          </div>

          {view === "payoff" && (
            <>
              <section className="rounded-xl border border-border/60 bg-card p-4 shadow-sm">
                <div className="mb-2 flex items-center justify-between">
                  <div className="text-sm font-semibold">{t("options.payoff.title")}</div>
                  <div className="flex items-center gap-2">
                    {result && resultRequest && (
                      <>
                        <button type="button" onClick={() => exportSnapshot("json")} className="flex items-center gap-1 rounded-md border px-2 py-1 text-xs text-muted-foreground hover:text-foreground">
                          <Download className="h-3.5 w-3.5" />{t("options.exportJson")}
                        </button>
                        <button type="button" onClick={() => exportSnapshot("csv")} className="flex items-center gap-1 rounded-md border px-2 py-1 text-xs text-muted-foreground hover:text-foreground">
                          <Download className="h-3.5 w-3.5" />{t("options.exportCsv")}
                        </button>
                      </>
                    )}
                    {loading && (
                      <span className="flex items-center gap-1.5 text-xs text-muted-foreground">
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        {t("options.builder.analyzing")}
                      </span>
                    )}
                  </div>
                </div>
                <OptionsPayoffChart
                  curve={result?.expiry_curve ?? { spot: [], pnl: [] }}
                  entrySpot={resultRequest?.entry_spot ?? params.entry_spot}
                  breakevens={summary?.breakevens ?? []}
                  comparisonCurves={comparisonCurves}
                />
              </section>
              <PayoffComparisons
                label={label} alternatives={alternatives} legs={legs} comparisons={result?.comparisons}
                onChange={(label, alternatives) => setDraft((d) => ({ ...d, label, alternatives }))}
              />
            </>
          )}

          {view === "scenarios" && (
            <>
              <section className="rounded-xl border border-border/60 bg-card p-4 shadow-sm">
                <label htmlFor="option-expiry-spots" className="text-xs text-muted-foreground">
                  {t("options.expiryScenarios.input")}
                </label>
                <input
                  id="option-expiry-spots"
                  type="text"
                  value={params.expiry_spots_text ?? ""}
                  onChange={(e) => setParams({ ...params, expiry_spots_text: e.target.value })}
                  placeholder="90, 100, 110"
                  className="mt-1 w-full rounded-md border border-border/60 bg-background px-2 py-1.5 text-sm outline-none focus:ring-2 focus:ring-primary/40"
                />
              </section>
              {!!result?.expiry_scenarios?.length && (
                <section className="overflow-x-auto rounded-xl border border-border/60 bg-card p-4 shadow-sm">
                  <h2 className="mb-2 text-sm font-semibold">{t("options.expiryScenarios.title")}</h2>
                  <table className="w-full text-sm tabular-nums">
                    <thead><tr className="text-start text-muted-foreground">
                      <th className="p-2 text-start">{t("options.expiryScenarios.spot")}</th>
                      <th className="p-2 text-end">{t("options.expiryScenarios.pnl")}</th>
                      <th className="p-2 text-end">{t("options.expiryScenarios.return")}</th>
                    </tr></thead>
                    <tbody>{result.expiry_scenarios.map((row, index) => (
                      <tr key={index} className="border-t border-border/40">
                        <td className="p-2">{row.spot.toLocaleString()}</td>
                        <td className="p-2 text-end">{row.pnl.toLocaleString(undefined, { maximumFractionDigits: 2 })}</td>
                        <td className="p-2 text-end">{row.return_percent == null ? "—" : `${row.return_percent.toFixed(2)}%`}</td>
                      </tr>
                    ))}</tbody>
                  </table>
                </section>
              )}
              {resultRequest && <StrategyScenarioComparison request={resultRequest} />}
              <section className="rounded-xl border border-border/60 bg-card p-4 shadow-sm">
                <div className="mb-2 text-sm font-semibold">{t("options.scenario.title")}</div>
                <OptionsScenarioMatrix grid={result?.scenario_grid ?? { iv_values: [], spot: [], pnl: [] }} />
                {result && result.limitations.length > 0 && (
                  <ul className="mt-2 list-disc ps-5 text-xs text-muted-foreground">
                    {result.limitations.map((lim, i) => <li key={i}>{lim}</li>)}
                  </ul>
                )}
              </section>
            </>
          )}

          {view === "greeks" && (
            <>
              {result && <GreeksCards greeks={result.greeks} />}
              <VolatilitySurfaceGrid />
            </>
          )}
        </div>
      </div>

      <p className="pb-2 text-xs text-muted-foreground">{t("options.disclaimer")}</p>
    </div>
  );
}
```

Then remove the old chain table and its tests (staged with `git rm` in Step 6) and remove its `lint-ui.config.json` exception. Edit `vibe-trading/frontend/lint-ui.config.json` and remove this object (and its trailing comma):

```json
    {
      "file": "frontend/components/options/OptionsChainTable.tsx",
      "reason": "nearest-strike row selection/truncation around the server ATM strike (ordering only)"
    },
```

(Task 6 added the equivalent exception for `OptionChainPicker.tsx`.)

- [ ] **Step 4: Run the page test and the full options-frontend sweep**

Run:
```bash
cd vibe-trading && npx vitest run frontend/pages/__tests__/OptionsLab.test.tsx frontend/components/options frontend/lib/__tests__/options.test.ts frontend/lib/__tests__/api.test.ts frontend/i18n/__tests__/i18n.test.ts
```
Expected: PASS for all files. Fix any residual expectations (e.g. if `flush()` needs a second `advanceTimersByTimeAsync(0)` for the chained `setDraft` → debounce order).

- [ ] **Step 5: Run lint, typecheck, and the backend chain tests**

Run:
```bash
cd vibe-trading && node frontend/lint-ui.mjs && npm run lint
cd ../ && .venv/bin/python -m pytest trading/tests/interface/test_fastapi_app.py -q -k "option_chain"
```
Expected: `lint-ui: clean`, `tsc --noEmit` with no errors, backend PASS.

- [ ] **Step 6: Commit**

```bash
git add vibe-trading/frontend/pages/OptionsLab.tsx vibe-trading/frontend/pages/__tests__/OptionsLab.test.tsx vibe-trading/frontend/lint-ui.config.json
git rm vibe-trading/frontend/components/options/OptionsChainTable.tsx \
       vibe-trading/frontend/components/options/__tests__/OptionsChainTable.test.tsx \
       vibe-trading/frontend/components/options/__tests__/OptionsChainLanguage.test.tsx
git commit -m "feat(options): single Options Lab workspace with context bar, chain picker and result tabs"
```

---

## Final verification (after Task 8)

Run from `vibe-trading/`:
```bash
npm run test:frontend
node frontend/lint-ui.mjs
npm run lint
```
Expected: whole frontend suite green (the old `OptionsChain*` tests are gone; `OptionsChainWidget`/`VolSurfaceWidget` still compile against the mapped chain client), lint clean, tsc clean.

Run from repo root:
```bash
.venv/bin/python -m pytest trading/tests/interface/test_fastapi_app.py -q -k "option_chain"
```
Expected: PASS.

## Risks / known limits

- `OptionsLab.tsx` grows to ~380 lines; it is the one state owner by design. If it exceeds the package's complexity ceiling, extract the two view-tab branches (`ScenariosTab`, `GreeksTab`) verbatim later — do not add new state.
- The chain route still returns only the expiries the broker fetched (Dhan without expiry returns all, Upstox requires an explicit date); the date input therefore drives the fetch instead of an expiry `<select>`, and no expiry list endpoint is added in this cut.
- `OptionsChainWidget` / `VolSurfaceWidget` (OpenUI) share `api.getOptionsChain`; they were not exercised beyond `api.test.ts` mapping tests.
- Non-English locale values for the new keys are English strings (parity tests pass; translation is deferred).
