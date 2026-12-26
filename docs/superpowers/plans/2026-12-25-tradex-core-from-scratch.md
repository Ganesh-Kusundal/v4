# TradeX Core Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a new, small trading app in its own folder that runs the Intraday Edge routine on NSE stocks with protected paper trades, without touching the old app.

**Architecture:** One Python package with six layers (`core < broker < market < orders < edge < api`) behind FastAPI, one React frontend with types generated from the backend, SQLite for state and Parquet for history. It is built from the bottom up, core infra first. Right after core infra, one task writes every shared shape as real code. From then on up to eight workers build side by side, each in its own files, and pages are built on mock answers until the real routes land. The work is ten steps, and each step ends with a check you can see.

**Tech Stack:** Python 3.13, uv, FastAPI, Pydantic v2, pydantic-settings, SQLite, Polars, dhanhq 2.3.0, pyotp, tenacity, structlog, httpx2, pytest, hypothesis, ruff, mypy, import-linter. React 19, Vite, TypeScript 5.9, Tailwind 4, shadcn/ui, TanStack Query and Table, react-router, lightweight-charts, openapi-typescript, openapi-fetch, MSW, Vitest, Playwright.

**Versions checked together on 25 December 2026:** fastapi 0.168.4, uvicorn 0.58.0, pydantic 2.14.4, pydantic-settings 2.16.4, polars 2.2.0, dhanhq 2.3.0, httpx2 2.18.2, pytest 9.2.0, import-linter 2.18; react 19.3.1, react-router 8.5.5, vite 8.4.6, typescript 5.9.3, lightweight-charts 5.4.0, openapi-typescript 7.13.0, msw 3.0.13, vitest 5.1.2; Node 22.22 or newer. Do not take TypeScript 7: openapi-typescript 7.13 refuses it.

**Spec:** `docs/superpowers/specs/2026-12-25-tradex-core-design.md`

Paths: `OLD` = `/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4`. `NEW` = `/Users/apple/Downloads/tradex-core`. All file paths below are relative to `NEW`. Commands starting `uv` run in `backend/`, commands starting `npm` or `npx` run in `frontend/`.

## Global Constraints

- `OLD` is read only: no edits, no commits, no restarts of the service on port 8000, no imports from it. Copy rules and expected numbers, never code files.
- Workers never read, print or write `.env*`, tokens or keys. The owner places `.env`. No worker logs in to Dhan; tests never use the network.
- Bind `127.0.0.1:8200` only. Vite dev server is 5273. Tests use temp folders and port 0.
- Every route handler is a plain `def`. No `async def` under `backend/tradex/api/routes/`.
- Files: at most 400 lines. Functions: complexity at most 10. No bare `except`, no `except Exception` without `raise`.
- Times are naive IST everywhere. Convert vendor times at the broker edge. Get the time from the injected `Clock`, never `datetime.now()` outside `core/clock.py`.
- A missing measurement is `None`, `null` on the wire and `–` on screen. Never a default number.
- Prices and money are floats, rounded only with `round2` and `round_to_tick`.
- Symbols are bare NSE symbols (`RELIANCE`), indices are `NIFTY` and `BANKNIFTY`.
- Lock files change only through `uv` and `npm`. Do not add a library that is not in Tech Stack without asking the integrator.
- The Contracts section is fixed. If a signature or model must change, stop and ask the integrator; do not work around it. The integrator changes it on `main` in its own commit and tells every running worker.
- No stubs, with two exceptions. Code from Task 4 may raise `NotReady` (501) and pages from Task 5 may say "Not built yet", until the task that owns the file fills it in. Task 24 checks that none is left. A file named in a task may already exist with its signatures; fill it in and keep the signatures.
- Each worker edits only the files its task lists. A page task also owns one mock file, `frontend/src/api/mocks/<feature>.ts`, and never edits another feature's. `frontend/src/api/schema.d.ts` is never edited or merged by hand: after a rebase run `npm run api` again and commit the result.
- Every page has a loading, an empty, an error and a stale state, each with a test (Tasks 11, 15, 20, 21, 22, 23).
- Interface text is English, plain and short. Colours: green pass, amber warning, red reject, always with a word or icon as well.
- Commit messages end with `Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>` or the worker's own model line. Commit in `NEW` only. Never push.

## Review Focus

1. **Broker times out while placing an order.** Expect UNKNOWN, kill switch on, lookup by key, and no second order (Task 13, Task 14).
2. **App stops between saving and sending an order.** Expect the order to be looked up on restart, never sent again (Task 14).
3. **Entry fills while you press Cancel, or a leg survives an exit.** Expect the position to show UNPROTECTED, not vanish (Task 14).
4. **Laptop sleeps, or Dhan stops answering, during the session.** Expect prices marked stale and orders refused after 60 seconds, not old prices shown as new (Task 10, Task 15).
5. **A page left open overnight or in two tabs.** Expect yesterday's desk to be archived, and the older tab to resync with a message rather than overwrite (Task 18, Task 21).

---

## Schedule

Ten steps. Tasks in one step run side by side. A step starts only when every task of the step before is merged and its check passes.

| Step | Tasks side by side | Check before the next step |
|---|---|---|
| 1 | 1 Folder and tools | `./check.sh` passes |
| 2 | 2 Shared core, 9 Indicators | `./check.sh` passes |
| 3 | 3 App base | `./check.sh` passes |
| 4 | 4 Contracts in code, 5 Page frame | Core infra check |
| 5 | 6 Sample source, 7 Instruments, universe, lake, 8 Dhan login and data, 11 Workspace page, 12 Paper broker, 16 Edge rules, 20 Edge page, 22 Journal tab | `./check.sh` passes, and each page opens on mock answers |
| 6 | 10 Live quotes, charts, sync, 13 Dhan orders (off), 15 Ticket, Portfolio, Safety, 17 Screener, 21 Desk cards, 23 Dashboard | Market check: Workspace on real routes, then the owner's yes for the first Dhan login |
| 7 | 14 Order service, 18 Desk, news, journal | Orders check: a paper trade by hand, a restart, the kill switch |
| 8 | 19 Proposals | Edge check: the whole routine on real routes |
| 9 | 24 End to end tests | `./check.sh` and `./check.sh e2e` pass |
| 10 | 25 Compare with the old app, then a market day | Whole app check: the owner decides |

What each task waits for:

| Task | Needs | Task | Needs | Task | Needs |
|---|---|---|---|---|---|
| 2 | 1 | 10 | 6, 7, 8, 9 | 18 | 7, 10, 16 |
| 3 | 1, 2 | 11 | 4, 5 | 19 | 14, 16, 18 |
| 4 | 2, 3 | 12 | 2, 4 | 20 | 4, 5 |
| 5 | 3 | 13 | 4, 8 | 21 | 4, 5, 20 |
| 6 | 2, 4 | 14 | 6, 7, 10, 12, 13 | 22 | 4, 5 |
| 7 | 2, 4 | 15 | 5, 11 | 23 | 4, 5 |
| 8 | 2, 4 | 16 | 2, 4, 9 | 24 | all before it |
| 9 | 1 | 17 | 6, 7, 9 | 25 | 24 |

**Who does what.** One integrator (the session's stronger model) hands out tasks, merges, and writes no feature code. Workers and reviewers are Sonnet, named as the model in every hand out. At most 8 workers at once. A worker never starts another agent.

**How each task runs.**
1. The integrator writes down the commit the task starts from and makes a git worktree of `NEW` on branch `task/NN-name`. No two workers share a worktree.
2. A fresh worker gets Global Constraints, Review Focus, Contracts and its own task, as files. It runs `uv sync` or `npm ci`, writes failing tests first, then code, then runs `./check.sh`, commits, and writes a short report file.
3. A fresh reviewer reads the task, the report and the diff, and gives two answers: does it match the task, and is the code good. Tasks 2, 4, 8, 12, 13, 14, 16 and 19 also get a review by the stronger model, because they handle money or everyone builds on them.
4. The same worker fixes what the review found, and the reviewer looks at the fix. After three rounds the integrator decides.
5. The integrator merges one branch at a time: rebase, `./check.sh`, merge, `./check.sh` again on `main`. It writes one line per finished task in a ledger file, so a stopped run can go on from there.

**How each step ends.** The integrator runs `./check.sh` on `main`, starts the app and does the step's check by hand in the browser. When real routes land, the pages that were built on mock answers are opened again on those routes in the same step. If a check fails, it is fixed before the next step starts. The owner is shown every named check.

## File map

```
CLAUDE.md  README.md  check.sh  .env.example  .gitignore
docs/{design,plan,framework}.md
reference-data/universe/*.csv  holidays.csv  vectors/*.json  sample/
backend/tradex/core/    settings clock money fees db schema.sql errors models log lock
backend/tradex/broker/  base dhan_http dhan_login dhan_data dhan_orders paper sample
backend/tradex/market/  models instruments universe lake indicators quotes poller charts sync
backend/tradex/orders/  models store risk kill_switch service reconcile portfolio
backend/tradex/edge/    models gates sizing evidence mood guardrails inputs news state desk screener proposals journal
backend/tradex/api/     app deps wiring_{market,orders,screener,desk,proposals} routes/{system,market,orders,desk,screener,proposals}
backend/tradex/cli.py
backend/tests/          same folders, plus conftest.py
frontend/src/api/       schema.d.ts (generated) client.ts mocks/
frontend/src/app/       main router shell pages StatusStrip
frontend/src/components/ (shared) ui/ (shadcn)
frontend/src/features/{workspace,edge,dashboard,portfolio,safety}/
frontend/e2e/
```

---

## Contracts

This is the agreed shape of the whole app. Task 4 turns the models, the interfaces and the route shapes into real code before anyone builds on them. Later tasks fill in the bodies. Tasks that run side by side never need each other's bodies.

| Part | Written by |
|---|---|
| `core/` | Task 2 |
| `broker/base.py`, every `models.py`, all signatures, route shapes, empty wiring files | Task 4 |
| code in `market/` | Tasks 6 (`quotes.py`), 7, 9 and 10 |
| code in `orders/` | Task 14 |
| the pure rules in `edge/` | Task 16 |
| the rest of `edge/` | Tasks 17, 18 and 19 |

**`core/models.py`** (Pydantic, frozen)

```python
Side = Literal["BUY", "SELL"]
Mode = Literal["paper", "live"]
OrderStatus = Literal["SENDING", "OPEN", "FILLED", "CLOSED", "CANCELLED", "REFUSED", "UNKNOWN", "NOT_PLACED"]

class Instrument: symbol: str; security_id: str; segment: Literal["NSE_EQ", "IDX_I"]; series: str | None; name: str; tick: float
class Bar: at: NaiveDatetime; open: float; high: float; low: float; close: float; volume: int     # volume 0 or more
class Quote:
    symbol: str; ltp: float; received_at: NaiveDatetime; last_trade_at: NaiveDatetime | None       # ltp, bid, ask above 0; volume 0 or more
    prev_close: float | None; open: float | None; high: float | None; low: float | None; volume: int | None
    bid: float | None; ask: float | None; bid_quantity: int | None; ask_quantity: int | None
    lower_circuit: float | None; upper_circuit: float | None
class BracketRequest: symbol: str; side: Side; quantity: StrictInt; entry: float; stop: float; target: float; source: Literal["ticket", "desk"]
class OrderView:
    id: str; status: OrderStatus; mode: Mode; symbol: str; side: Side; quantity: int; filled_quantity: int
    entry: float; stop: float; target: float; entry_price: float | None; exit_price: float | None
    unprotected: bool; reason: str | None; reason_code: str | None; exit_status: OrderStatus | None; exit_sent_at: NaiveDatetime | None
    charges: float | None; net_pnl: float | None; source: Literal["ticket", "desk"]; created_at: NaiveDatetime; updated_at: NaiveDatetime
class Position: symbol: str; side: Side; quantity: int; average_price: float; ltp: float | None; unrealised: float | None; protected: bool; order_id: str | None
class PortfolioView: mode: Mode; available: float | None; positions: list[Position]; closed_pnl: float; open_pnl: float | None; charges: float; net_today: float | None
class Limits: max_order_value, max_position_value, max_daily_loss: float | None; max_orders_per_minute: int | None
class KillState: on: bool; reason: str | None; since: NaiveDatetime | None
```

**`core/errors.py`**: `TradexError(code: str, message: str, status: int)` and subclasses `Refused` (422), `Conflict` (409), `Cooldown` (423), `StaleRevision` (409, code `STALE_REVISION`), `NotLoggedIn` (503), `RateLimited` (503), `BrokerRefused` (422, broker's own words), `OutcomeUnknown` (504), `UnknownSymbol` (404), `NotReady` (501, code `NOT_READY`, gone by Task 24). Every error leaves the API as `{"code": str, "message": str}`.

**`core/` functions**

```python
Clock = Callable[[], datetime]
def now_ist() -> datetime
def is_trading_day(day: date) -> bool            # raises CalendarMissing for a year not in holidays.csv
def previous_trading_day(day: date) -> date
def is_market_open(at: datetime) -> bool         # 09:15 <= at < 15:30 on a trading day
def entries_allowed(at: datetime) -> bool        # 09:15 <= at < 15:15 on a trading day
def round2(value: float) -> float                # half up
def round_to_tick(price: float, tick: float) -> float
def is_on_tick(price: float, tick: float) -> bool
def leg_charges(price: float, quantity: int, side: Side) -> float
def round_trip_charges(entry: float, exit: float, quantity: int, side: Side) -> float
class Database: __init__(path: Path); read() -> ContextManager[Connection]; write() -> ContextManager[Connection]
def hold_lock(path: Path) -> IO[str]     # fcntl.flock; raises AlreadyRunning; freed when the process ends
```

**`core/settings.py`** `Settings` (env prefix `TRADEX_`): `mode: Mode = "paper"`, `data_source: Literal["dhan", "sample"] = "dhan"`, `dhan_login: Literal["totp", "token"] = "totp"`, `home: Path = ~/tradex-core-data/home` (state, cache, lock file; the property `state_dir` is `home / "sample"` for sample data, else `home`, and the database, the lock and `doctor` use it), `lake_root: Path = ~/tradex-core-data/lake`, `sample_at: datetime | None = None`, `sample_scenario: Path | None = None`, `paper_capital: float = 100000`, and four limits with **no default**: `max_order_value`, `max_position_value`, `max_daily_loss`, `max_orders_per_minute` (all `| None`). Dhan names keep their usual form: `DHAN_CLIENT_ID`, `DHAN_ACCESS_TOKEN`, `DHAN_PIN`, `DHAN_TOTP_SECRET`, typed `SecretStr`. `.env` is read from the top of `NEW` by a full path worked out from the package's own place, and never under pytest.

**Tables** (`core/schema.sql`, written by Task 2). Times and days are ISO text. A `body` column holds the named model as JSON.

| Table | Columns |
|---|---|
| `orders` | every `OrderRecord` field plus `day`; `id` primary; `client_key`, `broker_key`, `exit_key` each unique |
| `order_events` | `id` primary, `order_id`, `at`, `status`, `detail` |
| `paper_orders` | `key` primary, `broker_order_id` unique, `kind` (`ENTRY` or `EXIT`), `symbol`, `side`, `quantity`, `filled_quantity`, `entry`, `stop`, `target`, `entry_price`, `exit_price`, `status`, `legs`, `created_at`, `updated_at` |
| `desk_state` | `id` (always 1), `day`, `revision`, `body` (`DeskState`) |
| `desk_archive` | `day` primary, `body` (`DeskState`) |
| `proposals` | `token` primary, `symbol`, `body` (`Proposal`), `expires_at`, `used_at` |
| `news` | `id` primary, `symbol`, `headline`, `publisher`, `published_at`, `url`, `typed_by_user`, `fetched_at` |
| `journal` | `id` primary, `day`, `symbol`, `order_id`, `body` (`JournalEntry`) |
| `sync_days` | `symbol`, `day`, `bars`; primary (`symbol`, `day`) |
| `app_state` | `key` primary, `value` (JSON: the kill switch, the watchlist) |

**`broker/base.py`**

```python
class BrokerOrder: key: str | None; broker_order_id: str; status: Literal["OPEN", "FILLED", "CLOSED", "CANCELLED", "REFUSED"]
    filled_quantity: int; entry_price: float | None; exit_price: float | None; working_legs: set[Literal["ENTRY", "STOP", "TARGET"]]; message: str | None
class MarketDataSource(Protocol):
    def instruments(self) -> list[Instrument]
    def quotes(self, instruments: Sequence[Instrument]) -> dict[str, Quote]
    def minute_bars(self, instrument: Instrument, start: datetime, end: datetime) -> list[Bar]
    def daily_bars(self, instrument: Instrument, start: date, end: date) -> list[Bar]
class OrderBroker(Protocol):
    mode: Mode
    def place_bracket(self, instrument: Instrument, request: BracketRequest, key: str) -> str
    def cancel_entry(self, broker_order_id: str) -> None    # a waiting entry; stop and target of any filled part stay
    def cancel_all(self, broker_order_id: str) -> None      # every leg still working, for exits only
    def place_exit(self, instrument: Instrument, side: Side, quantity: int, key: str) -> str   # side is what we send: SELL closes a long
    def orders(self) -> list[BrokerOrder]                   # each exit is its own row, under its exit key
    def positions(self) -> dict[str, int]                   # signed net quantity
    def available_funds(self) -> float
    def on_quotes(self, quotes: Mapping[str, Quote]) -> None  # paper fills here, live does nothing
```

Broker calls raise only `BrokerRefused`, `OutcomeUnknown`, `RateLimited`, `NotLoggedIn`. An exit's row is `FILLED` when it is done, with its average fill in `exit_price`; its `entry_price` is `None` and its `working_legs` is empty.

**`market/`**

```python
class InstrumentBook(source: MarketDataSource, cache_dir: Path, clock: Clock): get(symbol: str) -> Instrument; search(text: str, limit: int = 20) -> list[Instrument]
def load_universe(name: str = "nifty500") -> list[UniverseMember]     # symbol, company, industry, series, isin
class Lake(root: Path, clock: Clock, known_volumes: Mapping[str, float] = {}): bars(symbol, start: datetime, end: datetime) -> DataFrame; daily(symbol, days: int) -> DataFrame
    average_volume(symbols, sessions: int = 20) -> dict[str, float]; pace_profile(symbols, sessions: int = 20) -> DataFrame
    session_counts(symbols, start: date, end: date) -> DataFrame; write(symbol, bars: DataFrame, kind: str) -> int; last_day() -> date | None
    high_low(symbols, sessions: int = 252) -> DataFrame              # symbol, high, low
def has_jump(closes: Sequence[float]) -> bool                        # over 25% between two closes in a row: a split or bonus
# market/indicators.py, owned by Task 9
def resample(bars, minutes: int) -> DataFrame; def ema(close, span: int) -> Series; def session_vwap(bars) -> Series
def wilder_atr(bars, length: int = 14) -> float | None; def daily_beta(stock, index, sessions: int = 252) -> float | None
class QuoteBook(clock: Clock): update(quotes) -> None; get(symbol) -> Quote | None; fresh(symbol, max_age: float = 60) -> Quote; snapshot() -> dict[str, Quote]
class QuotePoller(source, instruments, book, watched: Callable[[], set[str]], universe: list[str], clock: Clock, on_quotes, on_tick: list[Callable[[], None]]): tick() -> None; start() -> None; stop() -> None
class ChartService(lake, source, instruments, book, clock): chart(symbol, timeframe, days: int) -> ChartOut; session_bars(symbol) -> DataFrame
class LakeSync(lake, source, instruments, db, clock): run(symbols, start: date, end: date) -> SyncReport
```

Bar tables have columns `at, open, high, low, close, volume`. `ema` is null for the first `span - 1` rows.

Rules for `Lake`: it never returns a bar at or after `clock()`. `known_volumes` wins over the measured average volume and is used only by sample scenarios. `high_low` leaves out a symbol with fewer than the asked sessions. A symbol with a jump (`has_jump`) inside the asked window is left out of `average_volume`, `pace_profile` and `high_low`, and `daily` gives no rows for it.

Task 4 writes these in `market/models.py`:

```python
Timeframe = Literal["1m", "5m", "15m", "1h", "1D"]
class UniverseMember: symbol, company, industry, series, isin: str
class Candle: time: int; open, high, low, close: float; volume: int  # time is the IST clock time counted as if it were UTC seconds
class ChartOut: symbol: str; timeframe: Timeframe; candles: list[Candle]; ema20, ema50, vwap: list[float | None]; as_of: NaiveDatetime; stale: bool   # lines are as long as candles
class QuotesOut: quotes: dict[str, Quote]; stale: list[str]          # stale: older than 60 seconds in market hours; no quote yet: left out
class Watchlist: symbols: list[str]
class SyncReport: asked, fetched, skipped: int; failed: list[str]
```

**`orders/`**

```python
class KillSwitch(db, clock): state() -> KillState; turn_on(reason: str) -> None; turn_off() -> None     # KillState: on, reason, since
class RiskContext:                                                   # orders/models.py, like OrderRecord
    now: NaiveDatetime; instrument: Instrument; quote: Quote | None; limits: Limits; kill_switch: KillState   # outside NSE_EQ: NOT_TRADABLE
    day_pnl: float | None                                            # closed plus open, None when a price is missing
    exposure: float                                                  # filled positions plus working entries, in rupees
    orders_last_minute: int; symbol_active: bool
def check_risk(request: BracketRequest, context: RiskContext) -> Refused | None
class OrderStore(db, clock, mode): create(request, client_key) -> OrderRecord; get(order_id) -> OrderRecord; by_client_key(client_key) -> OrderRecord | None
    update(order_id, **changes) -> OrderRecord; list(day: date | None = None) -> list[OrderView]; working() -> list[OrderRecord]
class OrderService(store, broker, instruments, book, limits, kill_switch, clock):
    place_bracket(request: BracketRequest, client_key: str) -> OrderView; cancel(order_id: str) -> OrderView; exit_position(symbol: str) -> OrderView
class Reconciler(store, broker, kill_switch, clock): recover_on_start() -> None; tick() -> None
def build_portfolio(store, broker, book, clock) -> PortfolioView
```

An `OrderStore` reads and writes its own mode only. At start, working orders of the other mode are warned about loudly, and going from live to paper with a live position open refuses to start. `OrderService.cancel` uses `cancel_entry`. `place_bracket` raises only before a row is saved; after that, refused (with `reason_code`) and unknown are statuses, never exceptions. A new exit, for the quantity left, is allowed only once the last is `CANCELLED`, `REFUSED` or `NOT_PLACED`.

`OrderRecord` is the stored row: every `OrderView` field plus `client_key, broker_key, broker_order_id, exit_key, exit_broker_order_id`. An order with `filled_quantity` above 0 is `FILLED` until its position is closed. A `FILLED` order is unprotected whenever `STOP` or `TARGET` is missing from the broker's `working_legs`.

**`edge/models.py`** (`EvidenceInputs` and `Evidence` follow below)

```python
Catalyst = Literal["None", "Quarterly Results", "Global Cues", "Sector News"]
class TradePlan: side: Side; entry: float; stop: float; target: float                # all above 0
class GateResult: number: int; name: str; passed: bool | None; reasons: list[str]
class GateReport: gates: list[GateResult]; all_passed: bool; auto_reject: bool; warnings: list[str]
class SizePlan: quantity: int; gross_quantity: int; max_risk: float; risk_per_share: float; loss_at_stop: float; charges_at_stop: float
    gain_at_target: float; charges_at_target: float; reward_ratio: float | None; capital_used: float; capital_percent: float   # reward_ratio is after charges
class NewsItem: id: str; headline: str; publisher: str; published_at: NaiveDatetime; url: str; typed_by_user: bool
class Attestations: circuit_prone, trade_to_trade, low_free_float, corporate_action_checked, chasing_confirmed, fresh_news_confirmed: bool = False
class Candidate: symbol: str; industry: str; source: str; catalyst: Catalyst; status: Literal["RAW", "WATCHLIST", "UNCERTAIN", "ACTIVE_TRADE"]
    range_minutes: Literal[15, 30] = 15; plan: TradePlan | None; capital: float = 100000; risk_percent: float = 1.0; attestations: Attestations; order_id: str | None   # capital, risk_percent above 0
class Macro: us_change: float | None; gift_nifty: Literal["Positive", "Flat", "Negative"] | None; crude, dollar: Literal["Up", "Flat", "Down"] | None
class Alert: code: str; message: str; symbols: list[str]
class RoutineStep: number: int; done: bool
class MarketEvent: at: str; text: str                                # at is "HH:MM"
class JournalEntry: id: str; day: date; symbol: str; industry: str; reason: str; catalyst: Catalyst; mood: str; gates_passed: int
    entry: float | None; stop: float | None; outcome: Literal["Profit", "Loss", "Breakeven", "No-Trade"]; net_pnl: float; followed_process: bool | None; order_id: str | None
class Split: name: str; trades: int; win_rate: float | None; net_pnl: float   # every win_rate is a percent, 0 to 100
class JournalStats: trades: int; win_rate, average_win, average_loss, payoff_ratio: float | None; running_total: list[float]; by_process, by_catalyst, by_mood: list[Split]
class DeskState: day: date; revision: int; macro: Macro; routine: list[RoutineStep]; events: list[MarketEvent]; candidates: list[Candidate]
    cooldown: bool; last_loss_symbol: str | None; no_trade_override: bool
class CandidateView: candidate: Candidate; evidence: Evidence; gates: GateReport; size: SizePlan | None; news: list[NewsItem]; news_failed: bool
    plan: TradePlan | None                                           # the saved plan, or the default one
class DeskView: day: date; revision: int; macro: Macro; mood: str; no_trade_day: bool; no_trade_override: bool; routine: list[RoutineStep]; events: list[MarketEvent]
    candidates: list[CandidateView]; alerts: list[Alert]; cooldown: bool; last_loss_symbol: str | None; journal_drafts: list[JournalEntry]
class Proposal: token: str; expires_at: NaiveDatetime; expires_in_s: int; request: BracketRequest; gates: GateReport; size: SizePlan
class ScreenerRow: symbol: str; industry: str; ltp: float; day_change: float | None; gap: float | None; volume: int | None; pace: float | None; atr_percent: float | None; atr_in_range: bool | None; high: float | None; low: float | None
class SectorRow: industry: str; change: float | None; members: int; covered: int
class ScreenerOut: as_of: NaiveDatetime; session_day: date; stale: bool; covered: int; total: int; nifty_change: float | None; pace_minutes: int | None; rows: list[ScreenerRow]; sectors: list[SectorRow]
# what the desk routes take; every one but SizeRequest also carries `revision: int`
class DeskPatch: macro: Macro | None; routine: list[RoutineStep] | None; events: list[MarketEvent] | None; no_trade_override: bool | None
class AddCandidates: symbols: list[str]; source: str; catalyst: Catalyst = "None"
class CandidatePatch: range_minutes: Literal[15, 30] | None; capital, risk_percent: float | None (above 0); plan: TradePlan | None; catalyst: Catalyst | None; attestations: Attestations | None
class TypedNews: headline: str; publisher: str; published_at: NaiveDatetime; url: str
class ResetAnswers: liquidity, volatility, avoid_list, catalyst, setup: bool   # the five gates, gone through again
class SizeRequest: symbol: str; side: Side; entry, stop, target: float; capital: float = 100000; risk_percent: float = 1   # every number above 0
```

A field left out of a patch stays as it is. `followed_process` is empty only in a draft; `POST /journal` refuses it empty. A candidate with no saved plan uses `default_plan`, side `BUY` when `strength` is 0 or more, else `SELL`. No `strength` means no plan.

```python
class EvidenceInputs:
    instrument: Instrument; quote: Quote | None; nifty_quote: Quote | None
    average_volume: float | None; expected_volume: float | None      # 20 sessions; expected by this minute
    session_bars: DataFrame; previous_bars: DataFrame                # 1 minute bars: this session, earlier sessions
    daily_bars: DataFrame; nifty_daily_bars: DataFrame; range_minutes: Literal[15, 30]; now: NaiveDatetime
class Evidence:                                                      # every field may be None unless it says otherwise
    session_day: date; as_of: NaiveDatetime; bars_at: NaiveDatetime; price: float; prev_close: float; day_change: float; gap: float
    nifty_change: float; strength: float                             # day change minus NIFTY's, in points of percent
    average_volume: float; volume_today: float; pace: float; pace_minute: str
    bid: float; ask: float; bid_quantity: int; spread_percent: float
    atr_15m: float; atr_daily: float; atr_percent: float; atr_timeframe: Literal["15m", "Daily"]
    vwap: float; vwap_upper: float; vwap_lower: float; vwap_status: Literal["above", "below", "choppy"]
    range_minutes: int                                               # never None; 15 unless the candidate says 30
    range_high: float; range_low: float; range_complete: bool        # range_complete is never None
    breakout: Literal["up", "down", "none"]; breakout_multiple: float
    beta: float; series: str; circuit_prone: bool; trade_to_trade: bool
```

In market hours, bars from another day, or older than a limit that `measure` states, make VWAP, range and breakout `None`; `bars_at` is the newest bar used. Percent fields hold percent (`0.65` means 0.65%). `atr_percent` uses the 15m ATR when there is one, else the daily ATR, and `atr_timeframe` says which. Low free float is never measured, it is only an answer from the user. `PATCH /desk/candidates/{symbol}` changes a candidate's `range_minutes`, `capital`, `risk_percent`, plan, catalyst and attestations. Gate 1, the size shown and `propose` all use these stored values.

```python
def evaluate(evidence: Evidence, plan: TradePlan | None, quantity: int | None, attestations: Attestations, news: list[NewsItem], catalyst: str) -> GateReport
def plan_position(capital: float, risk_percent: float, plan: TradePlan, tick: float, max_order_value: float | None) -> SizePlan
def default_plan(evidence: Evidence, side: Side, tick: float) -> TradePlan | None
def measure(inputs: EvidenceInputs) -> Evidence
def market_mood(macro: Macro) -> str
def is_no_trade_day(state: DeskState, reports: list[GateReport]) -> bool
def guardrail_alerts(views: list[CandidateView]) -> list[Alert]
def guess_catalyst(headline: str) -> Catalyst
class InputGatherer(charts, source, lake, instruments, book, clock): gather(symbol: str) -> EvidenceInputs
class NewsService(db, clock, fetch): for_symbol(symbol: str) -> tuple[list[NewsItem], bool] (the items, and true when the fetch failed); add_typed(symbol, headline, publisher, published_at, url) -> NewsItem
class DeskStore(db, clock): load() -> DeskState; save(state: DeskState, expected_revision: int, journal: JournalEntry | None = None) -> DeskState (both written together); archived() -> list[DeskState]
class DeskService(store, gatherer, news, journal, orders: OrderStore, instruments, universe: list[UniverseMember], max_order_value: float | None, clock)   # reads orders, never writes them
    view() -> DeskView; update(revision, changes: DeskPatch) -> DeskView
    add_candidates(revision, new: AddCandidates) -> DeskView; edit_candidate(revision, symbol, changes: CandidatePatch) -> DeskView
    remove_candidate(revision, symbol) -> DeskView; add_news(revision, symbol, item: TypedNews) -> DeskView
    watch(revision, symbol) -> DeskView; unwatch(revision, symbol) -> DeskView; complete_reset(revision, answers: ResetAnswers) -> DeskView
    size(request: SizeRequest) -> SizePlan; log_trade(entry: JournalEntry) -> JournalEntry
    # for Task 19 only
    evaluate_now(symbol, plan: TradePlan | None = None) -> CandidateView   # judges `plan` when given; confirm passes the proposal's
    mark_uncertain(symbol, order_id) -> None; mark_active(symbol, order_id) -> None; mark_released(revision, symbol) -> DeskView
class ScreenerService(book, lake, universe, clock): view(tab: str) -> ScreenerOut
class ProposalService(desk, orders, db, clock): propose(symbol, revision) -> Proposal; confirm(token) -> OrderView; release(symbol, revision) -> DeskView
class TradeJournal(db, clock): add(entry) -> JournalEntry; list() -> list[JournalEntry]; stats() -> JournalStats
```

**Wiring.** `api/deps.py` holds `Services`:

* `settings, clock, db`, always there.
* One typed field per part that starts as `None`: `source, dhan_session, universe, instruments, book, lake, charts, poller, order_store, orders, reconciler, kill_switch, screener, desk, news, journal, proposals`, and `portfolio: Callable[[], PortfolioView] | None`, set by `wire_orders`. The broker stays off `Services`.
* `on_quotes: list[Callable[[Mapping[str, Quote]], None]]`, `on_tick: list[Callable[[], None]]` (run on every poll, prices or not; the reconciler hangs on it), `watched: list[Callable[[], set[str]]]`, `status_parts: list[Callable[[], dict[str, object]]]`, `on_start` and `on_stop: list[Callable[[], None]]`.

`need(part: T | None) -> T` returns the part, or raises `NotReady` when it is `None`. Each file `api/wiring_{market,orders,screener,desk,proposals}.py` has one function `wire(services: Services) -> None`, owned by Tasks 10, 14, 17, 18 and 19. `build_services` calls them in that order. A `wire` that is not written yet does nothing, so the app always starts. A `wire` skips its own part when a part it needs is still `None`. `start()` runs `on_start` in order and starts the poller last, so orders are checked with the broker before the first price arrives. The poller reads `on_quotes`, `on_tick` and `watched` on every tick, so a part wired later is seen. Read `services.clock` when you need it and never keep a copy from before `wire_market` ran, because sample mode replaces it there.

**API** (all under `/api`, all JSON)

| Owner | Routes |
|---|---|
| Task 3 `system` | `GET /health`, `GET /status` |
| Task 10 `market` | `GET /instruments?q=`, `GET /quotes?symbols=`, `GET /charts/{symbol}?timeframe=&days=`, `GET /watchlist`, `PUT /watchlist` |
| Task 14 `orders` | `POST /orders/bracket` (header `Idempotency-Key`), `GET /orders`, `POST /orders/{id}/cancel`, `POST /positions/{symbol}/exit`, `GET /portfolio`, `POST /kill-switch` `{on, reason}` |
| Task 18 `desk` | `GET /desk`, `PATCH /desk` (macro, routine, events, no trade override), `POST /desk/candidates`, `PATCH /desk/candidates/{symbol}`, `DELETE /desk/candidates/{symbol}`, `POST /desk/candidates/{symbol}/news`, `POST /desk/candidates/{symbol}/watch`, `POST /desk/candidates/{symbol}/unwatch`, `POST /desk/reset-checklist`, `GET /desk/archive`, `POST /desk/size`, `GET /journal`, `POST /journal`, `GET /journal/stats` |
| Task 17 `screener` | `GET /screener?tab=` |
| Task 19 `proposals` | `POST /desk/proposals` `{symbol, revision}`, `POST /desk/proposals/{token}/confirm`, `POST /desk/candidates/{symbol}/release` |

Every desk write but `POST /journal` carries `revision` and returns the new `DeskView`. Bodies are the models above: `POST /orders/bracket` takes `BracketRequest`; `PATCH /desk` takes `DeskPatch`; candidates take `AddCandidates` and `CandidatePatch`; news takes `TypedNews`; the checklist takes `ResetAnswers`; watch, unwatch and release take `{revision}`; `DELETE` takes `?revision=`; the kill switch takes `{on, reason}`.

Answers: `GET /instruments` a list of `Instrument`; `GET /quotes` `QuotesOut`; `GET` and `PUT /watchlist` `Watchlist`; every order route `OrderView` (202 declared on the bracket and confirm routes), and `GET /orders` today's list of them; `POST /kill-switch` `KillState`; `GET /desk/archive` a list of `DeskState`; `GET /journal` a list of `JournalEntry`. `POST /journal` takes and answers a `JournalEntry` (send `id` empty) and needs no revision.

`GET /status` answers `StatusOut`, declared whole in Task 3 in `api/routes/system.py`, with `null` for parts that have not landed: `mode: Mode; data_source: str; market_open, entries_allowed: bool; missing_limits: list[str]; limits: Limits; prices_at: NaiveDatetime | None; prices_age_s: int | None (whole seconds from `prices_at` to `services.clock()`, worked out by the server); prices_stale: bool | None; lake_last_day: date | None; logged_in: bool | None; kill_switch: KillState | None; unprotected, unknown_orders: int | None; orders_age_s: int | None (seconds since the last successful order check, worked out by the server)`. Task 3 fills `mode, data_source, market_open, entries_allowed, missing_limits, limits`; Task 10 fills `prices_at, prices_age_s, prices_stale, lake_last_day, logged_in`; Task 14 fills `kill_switch, unprotected, unknown_orders, orders_age_s`. `limits` holds the four limits, each a number or `null`. `POST /desk/size` takes `SizeRequest`, answers a `SizePlan` and changes nothing.

---

## Part 1: core infra

### Task 1: New folder, tools and reference data

**Files:** Create: everything at the top level of `NEW` (`.env.example` lists every setting by name, no secrets, with the starting limits: order value 100000, position value 500000, daily loss 5000, 10 orders per minute; the app still refuses to trade when one is missing), `backend/pyproject.toml`, `backend/tradex/__init__.py` and layer packages, `backend/tests/conftest.py`, `backend/tests/test_rules.py`, an `__init__.py` in `backend/tests/` and in each of its folders `core, broker, market, orders, edge, api` (so two test files may share a name), `frontend/` skeleton, `reference-data/`.

**Interfaces:** Produces: `./check.sh`; frontend shell with the page list in `src/app/pages.ts`; pytest fixture `home(tmp_path)` and test helper `vectors(name)`.

- [ ] **Step 1: Owner gate.** Ask the owner to allow creating `NEW`. Run `ls NEW`; it must not exist. Then `git init -b main`.
- [ ] **Step 2: Copy documents.** Design, this plan and `OLD/docs/superpowers/specs/2026-12-18-intraday-edge-framework-source.md` become `docs/design.md`, `docs/plan.md`, `docs/framework.md`. Write a `CLAUDE.md` of at most 60 lines: what the app is, the layer order, the Global Constraints above, and `./check.sh`.
- [ ] **Step 3: Copy data.** `OLD/Dependencies/nifty*_list.csv` to `reference-data/universe/`. Write `holidays.csv` (`date,name`) from the 2026 and 2027 tables in `OLD/domain/src/tradex_domain/market_calendar.py`. Clone the lake with `cp -cR OLD/data/ohlcv <lake_root>/ohlcv` where `lake_root` is `~/tradex-core-data/lake`. Expected: `ls <lake_root>/ohlcv | wc -l` equals the same count in `OLD`.
- [ ] **Step 4: Sample set.** From the lake, write `reference-data/sample/`, in the lake's own folder layout (`ohlcv/symbol=X/year=Y/month=M/data.parquet`): 1 minute bars for `RELIANCE, HDFCBANK, ICICIBANK, SBIN, TCS, INFY, ITC, TATASTEEL, MARUTI, SUNPHARMA, LT, AXISBANK, NIFTY, BANKNIFTY` over 25 sessions ending 18 December 2026, and `daily.parquet` with their daily bars from November 2025. Keep it under 10 MB so it lives in git.
- [ ] **Step 5: Freeze the old numbers.** Write `reference-data/freeze_vectors.py`. Run it once with `OLD/.venv/bin/python -B` from a temp folder. It calls only these old pure functions: `tradex_execution.fees.schedule_for(product).breakdown(side, price, quantity).total` (intraday); `round_trip_fees` and `plan_position` in `tradex_application.desk.sizing`; `session_vwap`, `opening_range`, `wilder_atr`, `volume_pace`, `ols_beta` in `.desk.indicators`; `compute_session_vwap_orb` in `.desk.candidate`. Bars come from the two ITC files in `OLD/trading/tests/fixtures/recorded/`, resampled to **5 minutes** for `compute_session_vwap_orb` (it picks bars by position, which is only right for 5 minute bars) and to 15 minutes for ATR. It writes `vectors/{fees,sizing,indicators}.json` as lists of `{"input": ..., "expected": ...}`. Expected: three files with at least 20 cases each, and `git -C OLD status --short` unchanged from before. Gates have no vectors, because four gate rules change on purpose; the table in Task 16 covers them.
- [ ] **Step 6: Backend skeleton.** `uv init`, `uv add` the libraries, `uv add --dev` the test tools. Configure ruff (`C90` complexity 10, `BLE001`, `E722`, `ASYNC`), strict mypy, and an import-linter `layers` contract in the order `api, edge, orders, market, broker, core`.
- [ ] **Step 7: Write rule tests** in `tests/test_rules.py`: `test_no_async_route_handlers` (parses `api/routes/*.py`, asserts no `AsyncFunctionDef`), `test_no_file_over_400_lines`, `test_only_clock_reads_the_time` (no `datetime.now` or `date.today` outside `core/clock.py`). Give each rule test a small bad sample string so it is seen to fail.
- [ ] **Step 8: Frontend skeleton.** Vite React TypeScript template, Tailwind 4, shadcn/ui, a router, a left menu and a light and dark theme switch, in `src/main.tsx`, `src/app/pages.ts` and `src/app/Shell.tsx`. Install every frontend library in Tech Stack now, and the shadcn parts button, input, select, checkbox, dialog, table, tabs, tooltip, badge and card. After this only Tasks 3 and 24 touch `package.json`. Routes and menu links both come from one list in `src/app/pages.ts`, and every page is loaded with `React.lazy`, so the first download stays small. The list starts with Home (`features/dashboard/DashboardPage.tsx`, a title only); later tasks add their page to it. Dev proxy `/api` to `127.0.0.1:8200`. One Vitest test: the menu shows every page in the list.
- [ ] **Step 9: `check.sh`.** Runs ruff, mypy, lint-imports, pytest, then frontend `tsc --noEmit`, eslint, vitest, build. Stops at the first failure. Needs no network and should finish in under two minutes. Run it. Expected: exit 0.
- [ ] **Step 10: Commit** `chore: start tradex-core`.

### Task 2: Shared core

**Files:** Create: all of `backend/tradex/core/`. Modify: `tests/conftest.py`. Test: `tests/core/*`.

**Interfaces:** Produces: everything under `core/` in Contracts, and pytest fixtures `fixed_clock` and `db`.

- [ ] **Step 1: Write failing tests for money and fees.**

```python
def test_round_half_up(): assert round2(1.005) == 1.01
def test_tick(): assert round_to_tick(500.03, 0.05) == 500.05 and is_on_tick(500.05, 0.05) and not is_on_tick(500.03, 0.05)
@pytest.mark.parametrize("case", vectors("fees"))
def test_fees_match_old_app(case): assert leg_charges(**case["input"]) == pytest.approx(case["expected"], abs=0.01)
```

  Rates, same as the old app so the numbers match: brokerage 0.03% capped at ₹20 per order; exchange 0.00345%; SEBI 0.0002% (₹20 per crore); GST 18% on brokerage, exchange and SEBI; STT 0.025% on the sell side only; stamp duty 0.003% on **both** sides (the law charges only the buyer, the old app counts both to stay on the safe side); each part rounded to 2 places.
- [ ] **Step 2: Write failing tests for the clock.** Sunday 27 December 2026 and holiday 26 January 2027 are not trading days; `previous_trading_day(date(2026, 12, 28)) == date(2026, 12, 24)`; `entries_allowed` is false at 15:15 and true at 15:14:59; a date in 2028 raises `CalendarMissing`.
- [ ] **Step 3: Write failing tests for settings and the database.** `test_settings_refuse_the_real_home_under_pytest` (building `Settings` with the default `home` while `PYTEST_CURRENT_TEST` is set raises), `test_default_folders` (they are the ones in Contracts), `test_env_file_is_found_from_any_folder` and `test_env_file_is_not_read_under_pytest`, `test_missing_limit_is_none`, `test_secrets_do_not_print`, `test_write_rolls_back_on_error`, `test_two_threads_can_write` (50 inserts each from 2 threads, 100 rows), `test_schema_applies_twice`.
- [ ] **Step 4: Write failing tests for the lock file.** A second process that calls `hold_lock` on the same path gets `AlreadyRunning`. After the first process is killed, a new one gets the lock. Use real processes, not threads.
- [ ] **Step 5: Implement `core/`.** `Database.write()` uses `BEGIN IMMEDIATE`, WAL and a 5 second busy timeout. `schema.sql` holds the tables in Contracts, with those columns and unique keys.
- [ ] **Step 6: Run `./check.sh`.** Expected: exit 0. Commit `feat(core): settings, clock, money, database, lock`.

### Task 3: App base

**Files:** Create: `api/{app,deps}.py`, `api/routes/system.py`, `cli.py`, `README.md`, `frontend/src/api/{schema.d.ts,client.ts}`, `frontend/src/api/mocks/`, `frontend/src/app/StatusStrip.tsx`, `frontend/public/mockServiceWorker.js`. Modify: `frontend/src/{main.tsx,app/Shell.tsx,features/dashboard/DashboardPage.tsx}`, `check.sh`, `backend/pyproject.toml` (the `tradex` command), `frontend/{package.json,package-lock.json,vite.config.ts}`. Test: `tests/api/test_{app,system,startup}.py`, `tests/test_cli.py`, `StatusStrip.test.tsx`.

**Interfaces:** Consumes: `Settings`, `Clock`, `Database`, `hold_lock`. Produces: `Services` dataclass (`settings, clock, db`, the lists `status_parts, on_start, on_stop`, plus `start()` and `stop()`; Task 4 adds the rest of the Wiring part of Contracts), `build_services(settings, clock) -> Services`, `get_services(request) -> Services`, `create_app(services: Services) -> FastAPI`, commands `tradex serve` and `tradex doctor`, `npm run api`.

- [ ] **Step 1: App tests.** `test_health_answers` (200, `{"status": "ok"}`). `test_foreign_origin_is_refused` (403, code `BAD_ORIGIN`). `test_foreign_host_is_refused` (400). `test_our_own_pages_may_post` (`http://127.0.0.1` and `http://localhost`, with the port we serve on and with 5273). `test_errors_have_code_and_message`. `test_not_ready_is_501` (a test route that raises `NotReady` answers 501 with code `NOT_READY`). `test_unknown_api_path_is_json_404`. `test_slow_route_does_not_block_health`: while a test route sleeps for 1 second, `/health` answers in under 200 ms.
- [ ] **Step 2: Status, start and stop tests.** `/status` answers every field in Contracts, with `null` for the parts of Tasks 10 and 14, and no reply contains a value from the Dhan settings. Start order is lock file, database, services. A second copy exits with "TradeX Core is already running". Stopping frees the lock.
- [ ] **Step 3: Command tests.** `serve --port` (8200 when left out) runs uvicorn with one worker, always on `127.0.0.1`. `doctor` prints mode, data source, folders and missing limits, never a secret, and exits 1 if a limit is missing.
- [ ] **Step 4: Implement the backend.** `create_app` adds `TrustedHostMiddleware` for `127.0.0.1` and `localhost`, and a check that refuses `POST`, `PUT`, `PATCH`, `DELETE` whose `Origin` is present and not one of ours. `serve` also serves `frontend/dist`, with unknown paths going to `index.html`. Commands use `argparse`.
- [ ] **Step 5: Generate the frontend types.** `npm run api` exports the OpenAPI file and runs openapi-typescript. `check.sh` runs it and fails if `git diff` shows a change. Set up MSW with handlers typed from `schema.d.ts`. `mocks/index.ts` picks up every file in its folder by itself (`import.meta.glob`), so each page task adds one file of its own. `npm run dev:mock` runs the page on the mocks, without the backend; the built app never contains them.
- [ ] **Step 6: Status strip.** Tests first: it shows Paper or Live in words, market open or closed, and missing limits. If the server does not answer, it says "Not connected" and the page stops looking live. The strip sits in `Shell.tsx`, above every page. The home page is one line of text for now; Task 23 replaces it.
- [ ] **Step 7: Start the README**: install, first run, what each limit means. Under 100 lines when the app is finished.
- [ ] **Step 8: Run `./check.sh`.** Expected: exit 0. Commit `feat: app base`.

### Task 4: Contracts in code

**Files:** Create: `broker/base.py`, `{market,orders,edge}/models.py`, `market/{instruments,universe,lake,quotes,poller,charts,sync}.py`, `orders/{store,risk,kill_switch,service,reconcile,portfolio}.py`, `edge/{gates,sizing,evidence,mood,guardrails,inputs,news,state,desk,screener,proposals,journal}.py`, `api/routes/{market,orders,desk,screener,proposals}.py`, `api/wiring_{market,orders,screener,desk,proposals}.py`. Modify: `api/{app,deps}.py`, `frontend/src/api/schema.d.ts`. Test: `tests/test_contracts.py`.

**Interfaces:** Consumes: Tasks 2 and 3. Produces: every name in Contracts that Tasks 2 and 9 do not own, ready to import and type check. No behaviour. This is the only task that writes in files other tasks own, and it is merged before they start.

- [ ] **Step 1: Shape tests.** Every class and function named in Contracts can be imported from its file. Every model is frozen and refuses unknown fields. Each body that has not been written raises `NotReady`, except `wire`, which does nothing.
- [ ] **Step 2: Route tests.** The paths and methods in the OpenAPI file are exactly those in the API table, no more and no fewer, and each has a named request and response model. Calling one answers 501 `NOT_READY`.
- [ ] **Step 3: Wiring tests.** `build_services` calls the five `wire` functions in the order in Contracts, and the app starts while all five are still empty. `need(None)` raises `NotReady`. `start()` runs `on_start` in order and the poller last; `stop()` stops the poller first, then runs `on_stop` in turn from last to first.
- [ ] **Step 4: Implement.** Copy the signatures from Contracts exactly. `edge/` imports nothing from `market/indicators.py` here; Task 9 owns that file. Add no helper, no default and no logic that Contracts does not name. If a signature cannot be written as it stands, stop and ask the integrator.
- [ ] **Step 5:** Run `npm run api`, then `./check.sh`. Expected: exit 0. Commit `feat: contracts in code`.

### Task 5: Page frame

**Files:** Create: `frontend/src/components/{Price,StaleMark,EmptyState,ReasonList,ConfirmDialog}.tsx`, and one page file each that says "Not built yet": `frontend/src/features/workspace/WorkspacePage.tsx`, `frontend/src/features/edge/{EdgePage,DeskTab,JournalTab}.tsx`, `frontend/src/features/portfolio/PortfolioPage.tsx`, `frontend/src/features/safety/{SafetyPage,StopTrading}.tsx`. Modify: `frontend/src/app/{pages.ts,StatusStrip.tsx}`. Test: beside each component, `StatusStrip.test.tsx`.

**Interfaces:** Consumes: `/status` as declared in Task 3. Produces: the whole menu (Home, Workspace, Intraday Edge, Portfolio, Safety), the finished status strip, and these shared components:

```tsx
<Price value={number | null} at={string | null} stale={boolean} />
<StaleMark stale={boolean} at={string | null} />
<EmptyState title={string} hint={string} />
<ReasonList reasons={string[]} />   // gate reasons, or the message of a refusal
<ConfirmDialog open title confirmLabel onConfirm onCancel>{children}</ConfirmDialog>
```

- [ ] **Step 1: Component tests.** `Price` shows ₹ with two places and commas in the Indian style (`₹1,23,456.50`), a dash when empty, and grey with the time when stale. `ConfirmDialog` traps the focus, `Esc` cancels, and a second click on the confirm button while the first is running does nothing.
- [ ] **Step 2: Strip tests.** Paper or Live in words. Price age in seconds, amber when `prices_stale`. The kill switch in red with its reason. Unprotected and unknown order counts in red, each a link to Safety. A part that is `null` is not shown. It shows `StopTrading` on every page (empty until Task 15 fills it in).
- [ ] **Step 3: Menu test.** All five pages open from the menu, and each is loaded only when opened.
- [ ] **Step 4: Implement**, run `./check.sh`, look at it at 1440 and 1280 wide, light and dark. Commit `feat(ui): page frame`.

### Core infra check (after step 4)

- [ ] `./check.sh` passes on `main`.
- [ ] `uv run tradex serve`: the page opens at `127.0.0.1:8200` with the strip saying Paper and market open or closed, and no console errors.
- [ ] A second `uv run tradex serve` stops with "TradeX Core is already running".
- [ ] Stop the server: the strip says "Not connected".

---

## Part 2: broker data and market

### Task 6: Sample source and quote book

**Files:** Create: `broker/sample.py`. Fill in: `market/quotes.py`. Test: `tests/broker/test_sample.py`, `tests/market/test_quotes.py`.

**Interfaces:** Consumes: `core/`, `broker/base.py`. Produces: `QuoteBook`; `SampleMarket(folder: Path, scenario: Path | None, clock: Clock)` implementing `MarketDataSource`, with `stocks: list[SampleStock]` (`symbol, company, industry: str; average_volume: float | None`); `sample_clock(start: datetime) -> Clock`, which begins at `start` and moves on in real time.

- [ ] **Step 1: Write failing tests for `QuoteBook`.** `fresh` returns a quote 60 seconds old, raises `Refused` with code `STALE_PRICE` at 61 seconds and code `NO_PRICE` when missing. Updating one symbol keeps the others.
- [ ] **Step 2: Sample tests.** At 10:15 on 18 December 2026 `minute_bars` gives 60 bars and none from the future; `quotes` agrees with the last bar; volume is the day's total so far. The sample has a made up order book, one tick either side of the last price with 1,00,000 shares on each side, because old bars carry no book and Gate 1 needs one. A scenario file can replace a symbol's minute bars, daily bars, book, name, industry and average volume, and can add a made up symbol. Two reads of `sample_clock` one second apart differ by one second (use `now_ist`, with a fake in the test).
- [ ] **Step 3: Implement.** `uv run pytest tests/broker/test_sample.py tests/market/test_quotes.py -q` passes. Commit `feat(broker): sample market and quote book`.

### Task 7: Instruments, universe and lake

**Files:** Fill in: `market/{instruments,universe,lake}.py`. Test: `tests/market/test_{instruments,universe,lake}.py`.

**Interfaces:** Consumes: `MarketDataSource.instruments()`, `Clock`. Produces: `InstrumentBook`, `load_universe`, `Lake`.

- [ ] **Step 1: Instrument tests.** Given two `CHOLAFIN` rows, series `D1` listed after `EQ`, `get("CHOLAFIN").series == "EQ"` in either order. `BE` beats `D1`. Unknown symbol raises `UnknownSymbol`. `search("relia")` puts `RELIANCE` first. The list is downloaded once per day: two `get` calls on one day call `source.instruments()` once.
- [ ] **Step 2: Universe test.** `len(load_universe("nifty500")) >= 500`, every member has an industry, `load_universe("nifty9")` raises `ValueError`.
- [ ] **Step 3: Lake tests** on the sample set: `bars("RELIANCE", ...)` is sorted, unique by time, inside 09:15 to 15:29; rows with kind `EQ` and `equity` are both read; one file of each of the three shapes below is read together without an error; a bar marked provisional is left out; no bar at or after the clock is returned; a missing symbol gives an empty table with the right columns; `write` then `bars` gives the same rows; writing the same minute twice keeps the new one; a crash before `os.replace` leaves the old file intact; `write` refuses a Sunday; `high_low` gives the highest high and lowest low of the last 252 sessions and leaves out a symbol with fewer; `has_jump` is true for closes 100, 74 and false for 100, 76; a symbol with a jump inside the window has no average volume, no pace, no high and low and no daily rows, so the gates show unknown and not a wrong number (smaller bonus ratios are not caught).
- [ ] **Step 4: Implement.** Files on disk: `ohlcv/symbol=X/year=Y/month=M/data.parquet`, read with `pl.scan_parquet` limited to the needed months. The old files have three shapes: before December 2026 no `provisional` and `source` columns; in December both columns empty in 500 files and filled in 11. A plain read of the mix fails, so always read with one fixed schema (tested on all 511 symbols):

```python
SCHEMA = {"symbol": pl.String, "exchange": pl.String, "kind": pl.String, "timeframe": pl.String, "timestamp": pl.Datetime("ns"),
          "open": pl.Float64, "high": pl.Float64, "low": pl.Float64, "close": pl.Float64, "volume": pl.Int64, "provisional": pl.Boolean}
pl.scan_parquet(files, schema=SCHEMA, missing_columns="insert", extra_columns="ignore", hive_partitioning=False,
    cast_options=pl.ScanCastOptions(datetime_cast=["nanosecond-downcast", "convert-timezone"])
).filter(pl.col("provisional").fill_null(False).not_())
```

  Write to a temp file in the same folder, then `os.replace`. `pace_profile` returns `symbol, minute, expected_volume`: the mean volume traded by that minute over the previous sessions.
- [ ] **Step 5: Speed check.** `average_volume` and `pace_profile` for the Nifty 500 on the real lake copy finish in under 10 seconds together (`average_volume` alone took 1.4 seconds in our check). Record the number in the commit message. If slower, cache the result per day in `home/cache`.
- [ ] **Step 6:** `uv run pytest tests/market/test_instruments.py tests/market/test_universe.py tests/market/test_lake.py -q` passes. Commit `feat(market): instruments, universe and lake`.

### Task 8: Dhan login and data

**Files:** Create: `broker/{dhan_http,dhan_login,dhan_data}.py`. Test: `tests/broker/test_dhan_{http,login,data}.py`.

**Interfaces:** Consumes: `Settings`, errors, `Clock`. Produces: `StrictDhanHTTP`, `DhanSession(settings, clock).client() -> dhanhq`, `DhanData` implementing `MarketDataSource`, `Throttle(rate_per_second)`.

- [ ] **Step 1: Read the installed SDK** (`uv run python -c "import dhanhq; print(dhanhq.__file__)"`) and confirm that `dhanhq` keeps one HTTP object in its `dhan_http` attribute, which `StrictDhanHTTP` replaces. The SDK's `_send_request` catches every exception and returns a normal looking dict; that is what we replace.
- [ ] **Step 2: Error tests** with a fake HTTP session, one parametrised test:

| Reply | Expect |
|---|---|
| timeout, connection error, HTTP 500 to 599, `DH-908`, `DH-909`, HTTP 200 with a body that is not JSON | `OutcomeUnknown` |
| HTTP 401, `DH-901`, or `DH-906` with "token" in the message | `NotLoggedIn` |
| HTTP 429, `DH-904` | `RateLimited` |
| any other 4xx with a JSON error | `BrokerRefused` with Dhan's code and message unchanged |
| HTTP 200 JSON | the same `{"status": "success", "remarks": "", "data": ...}` shape the SDK gives |

  Also: timeout is 10 seconds, and no error text or log line contains the token.
- [ ] **Step 3: Login tests.** A saved token that still works is reused. A new token is made at most once per 2 minutes, even with two threads asking. The token file has mode `0600`. With `dhan_login="token"` a new token is never made and the error says to paste a new one.
- [ ] **Step 4: Data tests** from small recorded style replies: `SEM_TICK_SIZE` is in paise, so `5.0000` becomes `0.05`; only `NSE` segment `E` rows and the `NIFTY` and `BANKNIFTY` index rows are kept; vendor times become naive IST; bars outside 09:15 to 15:29 are dropped; a request for 200 days makes 3 calls of at most 90 days each; Dhan leaves out both ends of an intraday request, so it is sent with times, not only dates, the start one minute earlier and the end one minute later (never past now), the answer is cut to the asked window, and the first and the last asked bar both come back; 1,200 instruments make 2 quote calls; a missing book gives `bid is None`, not 0; previous close comes from `ohlc.close`.
- [ ] **Step 5: Implement.** Quotes: `quote_data`, throttle 0.8 per second, at most 1,000 per call. History: `intraday_minute_data` and `historical_daily_data`, throttle 4 per second, wait 1 second and retry once on `RateLimited`. NIFTY is segment `IDX_I`, security id 13.
- [ ] **Step 6:** `uv run pytest tests/broker -q` passes with no network. Commit `feat(broker): dhan login and data`.

### Task 9: Indicators

**Files:** Create: `market/indicators.py`. Test: `tests/market/test_indicators.py`. Pure functions only: no files, no database, no clock.

**Interfaces:** Consumes: nothing. Produces: `resample`, `ema`, `session_vwap`, `wilder_atr`, `daily_beta`.

- [ ] **Step 1: Indicator tests.** Match `vectors/indicators.json` for VWAP and ATR within 0.01. `resample` starts buckets at 09:15 and labels by start. `wilder_atr` with 13 bars is `None`. `ema` with span 20 is null for the first 19 rows. `daily_beta` with 29 pairs is `None`, with an index that never moves is `None`, and is 2.0 for a stock that always moves twice the index. Property test: VWAP lies between the session's lowest low and highest high.
- [ ] **Step 2: Implement.** `uv run pytest tests/market/test_indicators.py -q` passes. Commit `feat(market): indicators`.

### Task 10: Live quotes, charts and sync

**Files:** Fill in: `market/{poller,charts,sync}.py`, `api/routes/market.py`, `api/wiring_market.py`. Modify: `cli.py`. Test: `tests/market/test_{poller,charts,sync}.py`, `tests/api/test_{market,market_wiring}.py`, and new cases in `tests/test_cli.py`.

**Interfaces:** Consumes: Task 7 classes, Task 9 indicators, `MarketDataSource`, `QuoteBook`. Produces: `QuotePoller`, `ChartService`, `LakeSync`, `ChartOut(symbol, timeframe, candles, ema20, ema50, vwap, as_of, stale)`. Also the command `tradex sync`.

- [ ] **Step 1: Poller tests** with a fake clock. While open, a tick every 2.5 seconds covers the watched symbols and every 12th tick covers the universe as well. While closed, one tick per 5 minutes. A failed call keeps the old quotes with their old time, is logged once, and the next tick runs. After `RateLimited` it waits 5 seconds. `on_quotes` gets each batch. An error inside `on_quotes` does not stop the thread. A symbol that raises `UnknownSymbol` is skipped and logged once, and the others are still quoted: one test for a watched symbol, one for a universe symbol. `stop()` returns within 1 second.
- [ ] **Step 2: Sleep test.** Clock jumps 20 minutes: the next tick runs at once, and until it succeeds `book.fresh()` refuses with `STALE_PRICE`.
- [ ] **Step 3: Chart tests.** Lake history joins today's bars with no duplicate minute. The last candle uses the live quote. Today's bars are fetched at most once per minute per symbol. If Dhan fails, the chart still shows lake data with `stale=True`. Candle times are UTC seconds of the IST clock time, which is what the chart library shows as IST. EMA 20 is `None` for the first 19 points.
- [ ] **Step 4: Sync tests.** A full session is 360 bars. A symbol with 340 bars is fetched once and recorded in `sync_days`; the next run skips it. A session not finished yet is not marked complete. One failed symbol does not stop the rest and appears in the report. A symbol day that comes back empty is not recorded in `sync_days`, is listed as failed, and is fetched again on the next run. Two syncs at once: the second refuses. Sync refuses a `lake_root` inside the old app's folder.
- [ ] **Step 5: Join it to the app.** Tests first. `wire` picks `SampleMarket` or `DhanData` from `data_source`. In sample mode it first sets `services.clock` to `sample_clock(sample_at)`, or 10:15 on the last sample session when `sample_at` is empty, before any service is made. Then `Lake` reads the sample folder, `services.universe` is made from the sample stocks with their industries, and the scenario's average volumes go to `Lake` as `known_volumes`. In Dhan mode `services.universe` is `load_universe()`. `wire` also stores `source` and `dhan_session`. `start()` starts the poller and `stop()` stops it. Watched symbols are the watchlist, NIFTY and BANKNIFTY. A failed Dhan login still starts the app, with `logged_in=false`. `/status` gains its four Task 10 fields, with `prices_stale` true after 60 seconds in market hours. `sync --days 5` prints a report and exits 1 if any symbol failed. `doctor` also prints login state, token expiry, which quote fields are filled for `RELIANCE` and `NIFTY`, and the last lake day.
- [ ] **Step 6: Implement and add the routes**, watchlist in `app_state` with `RELIANCE, HDFCBANK, ICICIBANK, INFY, TCS` as the first list. `uv run pytest tests/market tests/api/test_market.py -q` passes. Commit `feat(market): live quotes, charts and sync`.

### Task 11: Workspace page

**Files:** Fill in: `frontend/src/features/workspace/WorkspacePage.tsx`. Create: `frontend/src/features/workspace/{Watchlist,PriceChart}.tsx`, `frontend/src/features/workspace/useQuotes.ts`, `frontend/src/api/mocks/workspace.ts`. Test: `*.test.tsx` beside each.

**Interfaces:** Consumes: `client.ts`, the market routes, Task 5's shared components. Produces: `useQuotes(symbols: string[])` (refetch every 2 seconds, paused when the tab is hidden).

- [ ] **Step 1: Tests.** Watchlist: add through search, remove, choose a row, shows price, day change and volume, `–` for missing. Chart: five timeframes `1m 5m 15m 1h 1D`; asks for the right one; shows candles, volume, EMA 20, EMA 50 and VWAP (no VWAP on `1D`); keeps the zoom when new data arrives.
- [ ] **Step 2: Implement.** `lightweight-charts` with one chart kept alive across symbol changes; use `setData` on a new symbol or timeframe and `update` for the last candle.
- [ ] **Step 3:** `npx vitest run src/features/workspace` passes. Look at the page in the browser with mocks at 1440 and 768 wide, light and dark. Commit `feat(ui): watchlist and chart`.

### Market check (after step 6)

- [ ] `./check.sh` passes on `main`.
- [ ] `TRADEX_DATA_SOURCE=sample uv run tradex serve`: search a stock, add it to the watchlist, see prices move, switch through the five timeframes.
- [ ] **Owner gate, first real Dhan login.** Ask first, because it may log the old app out. With the owner's yes, run `uv run tradex doctor` once. Fix any wrong quote field name now. The owner checks that the old app still works. If it was logged out, set `TRADEX_DHAN_LOGIN=token`.
- [ ] With the owner's yes, run `uv run tradex sync --days 5` into the lake copy, then open the Workspace page on real data.

---

## Part 3: orders and safety

### Task 12: Paper broker

**Files:** Create: `broker/paper.py`. Test: `tests/broker/test_paper.py`.

**Interfaces:** Consumes: `Database`, `Quote`, `round_trip_charges`. Produces: `PaperBroker(db, capital: float, clock)` implementing `OrderBroker`.

- [ ] **Step 1: Fill tests.** A buy limit at 500 with ask 500.05 waits; with ask 499.95 it fills at 499.95. With no book it uses the last price. Then stop 495: last price 494 exits at 494 (worse of the two), last price 495 exits at 495. Target 510: last price 512 exits at 510. If one update passes both, the stop wins. Sells mirror each case.
- [ ] **Step 2: Lifetime tests.** The same key placed twice gives one order and the same id. A new `PaperBroker` on the same database still shows the open position. `cancel_all` on a filled bracket removes both legs and keeps the position, with `working_legs` empty. `place_exit` for more than the position raises `BrokerRefused`. On the first quote at or after 15:15, or on any later day, every open entry is cancelled and every position is closed at that quote's last price, before stop or target is checked. A restart the next morning does the same with a position left from the day before. An exit is its own row in `orders()`, under its exit key: `FILLED`, its price in `exit_price`, `entry_price` `None` and `working_legs` empty. A quote older than 60 seconds fills nothing.
- [ ] **Step 3: Funds test.** Capital 1,00,000, one closed trade with ₹500 gross profit: available funds are 1,00,500 minus the charges.
- [ ] **Step 4: Implement.** The paper broker keeps its rows in `paper_orders` and changes state only in `on_quotes`, `cancel_all`, `place_exit` and `place_bracket`. `uv run pytest tests/broker/test_paper.py -q` passes. Commit `feat(broker): paper broker`.

### Task 13: Dhan orders, switched off

**Files:** Create: `broker/dhan_orders.py`. Test: `tests/broker/test_dhan_orders.py`.

**Interfaces:** Consumes: `DhanSession.client()`, `StrictDhanHTTP`. Produces: `DhanOrders(session)` implementing `OrderBroker` with `mode = "live"`.

- [ ] **Step 1: Tests with fake replies.** `place_bracket` calls `place_super_order` once with `NSE_EQ`, `LIMIT`, `INTRADAY`, entry, target, stop, no trailing, and the key as `tag`. A reply of success without an order id is `OutcomeUnknown`. Placing is never retried, on any error. `orders()` maps the super order list to `BrokerOrder` and matches by `correlationId`; it also reads the normal order list (`get_order_list`) and returns each exit, found by its `-X` key, as its own row in the shape Contracts gives. `cancel_all` cancels the entry leg while any part of it is unfilled, then the target and stop legs still working. `place_exit` sends an intraday market order for the quantity given, with the exit key as `tag`. A status word we do not know raises `OutcomeUnknown`, never a guess.
- [ ] **Step 2: Off test.** With `mode="paper"` nothing in the app creates `DhanOrders`.
- [ ] **Step 3: Implement.** Write the open questions for go live at the top of the file: static IP rule, how the stop leg fills, partial fills on super orders, short selling with super orders. `uv run pytest tests/broker/test_dhan_orders.py -q` passes. Commit `feat(broker): dhan orders, off by default`.

### Task 14: Order service

**Files:** Fill in: `orders/{store,risk,kill_switch,service,reconcile,portfolio}.py`, `api/routes/orders.py`, `api/wiring_orders.py`, `api/deps.py`. Test: `tests/orders/test_{store,risk,service,reconcile,portfolio}.py`, `tests/api/test_{orders,orders_wiring}.py`, `tests/orders/fake_broker.py`.

**Interfaces:** Consumes: `OrderBroker`, `InstrumentBook.get`, `QuoteBook.fresh`, `Database`, `PaperBroker`, `DhanOrders`. Produces: everything under `orders/` in Contracts.

- [ ] **Step 1: `FakeBroker`** that can answer normally, refuse, time out after recording the order, time out without recording it, fill part of an entry, and fill during `cancel_all`.
- [ ] **Step 2: Risk tests**, one per reason code, each starting from a request that passes: `KILL_SWITCH`, `MARKET_CLOSED`, `LIMITS_MISSING` (message names the setting), `ORDER_VALUE`, `POSITION_VALUE`, `DAILY_LOSS` (closed plus open), `TOO_MANY_ORDERS`, `STALE_PRICE`, `NO_PRICE`, `BAD_STOP`, `BAD_TARGET`, `BAD_QUANTITY`, `ALREADY_ACTIVE`, `OFF_TICK`, `OUTSIDE_CIRCUIT`. `POSITION_VALUE` counts filled positions, working entries and this order. `MARKET_CLOSED` applies whenever `entries_allowed(now)` is false. If the open P&L is unknown because a position has no price, or one older than 60 seconds, new entries are refused with `NO_PRICE`.
- [ ] **Step 3: Placing tests.**

```python
def test_saved_before_sent(): ...            # inside fake.place_bracket the row already exists as SENDING
def test_same_key_sends_once(): ...          # two calls, one broker order, equal ids
def test_same_key_other_body_conflicts(): ...# Conflict, code KEY_REUSED
def test_two_threads_one_symbol(): ...       # one accepted, one Refused ALREADY_ACTIVE
def test_refusal_keeps_broker_words(): ...   # status REFUSED, reason == broker message, kill switch still off
def test_rate_limit_is_a_refusal(): ...      # status REFUSED, code RATE_LIMITED
def test_timeout_is_unknown(): ...           # status UNKNOWN, kill switch on, nothing sent again
def test_slow_broker_does_not_block(): ...   # while place_bracket waits, kill switch and store.list answer in under 100 ms
```
- [ ] **Step 4: Recovery tests.** A `SENDING` or `UNKNOWN` order found at the broker takes the broker's state. If the broker's list was read successfully and the key has been missing for 60 seconds, it becomes `NOT_PLACED`. If the list cannot be read, it stays `UNKNOWN`. `recover_on_start` never calls `place_bracket`. The kill switch stays on until a person turns it off. Exits are looked up and settled the same way, on start and on every tick. `tick` also looks for today's `NOT_PLACED` keys: one found after all takes the broker's state and turns the kill switch on. On every tick a `FILLED` order is `unprotected=True` when `STOP` or `TARGET` is not in `working_legs`.
- [ ] **Step 5: Cancel and exit tests.** Cancel works with the kill switch on. Cancel on a partly filled order says to use Exit. If the entry fills during cancel, the order ends as `FILLED` with `unprotected=True`. Exit order: `cancel_all`, wait until `working_legs` is empty, read the position, save `exit_key`, then send. The quantity is the smaller of `filled_quantity` and the broker's position on the order's side, so a part filled order ends at zero and never turns into a position the other way. While an exit is saved and not known to be `REFUSED` or `NOT_PLACED`, another Exit sends nothing, from a second tab or after a restart too; only then may a new try use the next number (`-X2`). A filled exit makes the order `CLOSED` with that `exit_price`. If the legs do not go away within 5 seconds, or the exit is refused or unknown, the order stays `FILLED`, `unprotected=True`, with the reason. Exit with a zero position sends nothing.
- [ ] **Step 6: Portfolio tests.** One closed and one open trade give the right closed, open, charges and net numbers. A missing price gives `None` for the open part and the net, not zero. A broker position our records do not know about appears with `protected=False` and `order_id=None`.
- [ ] **Step 7: Implement.** Hold one lock only for the risk check and the first save, then release it before calling the broker. The broker key is `TX` plus 20 hex characters, the exit key adds `-X1`, then `-X2` for a new try (Dhan allows 30). `Reconciler.tick` reads `broker.orders()` once and updates every working order. Each state change adds a row to `order_events`.
- [ ] **Step 8: Routes.** A missing `Idempotency-Key` gives 400. An unknown outcome gives 202 with the order view, not an error. `/status` gains its three Task 14 fields. `POST /kill-switch` answers in under 100 ms while a fake broker is stuck in `place_bracket`.
- [ ] **Step 9: Join orders to the app.** Tests first. `wire` creates `PaperBroker` in paper mode and `DhanOrders` only in live mode. `start()` runs `recover_on_start`, then the poller. Each poll batch goes to `broker.on_quotes`, then `Reconciler.tick`. Watched symbols now include open orders and positions. In live mode the kill switch is on after every start. `uv run pytest tests/orders tests/api -q` passes. Commit `feat(orders): one safe order path`.

### Task 15: Order ticket, Portfolio and Safety pages

**Files:** Fill in: `frontend/src/features/portfolio/PortfolioPage.tsx`, `frontend/src/features/safety/{SafetyPage,StopTrading}.tsx`. Create: `frontend/src/features/workspace/OrderTicket.tsx`, `frontend/src/api/mocks/orders.ts`. Modify: `frontend/src/features/workspace/WorkspacePage.tsx`. Test: `*.test.tsx` beside each.

**Interfaces:** Consumes: `/status`, `/portfolio`, `/orders`, `POST /desk/size`, `POST /kill-switch`, Task 5's shared components. Produces: `StopTrading`, the button the strip already shows.

- [ ] **Step 1: Ticket tests.** Buy and Sell; entry, stop and target required; quantity is typed, or worked out by "Work out quantity", which asks `POST /desk/size`; the confirm window repeats side, quantity, entry, stop, target and money at risk; the button is locked while sending; one key per confirmed ticket, reused on retry; a refusal shows the server's words; UNKNOWN shows "We do not know yet if this order reached the broker. Do not send it again."
- [ ] **Step 2: Stop trading tests.** `StopTrading` asks for a reason and confirms before it turns the kill switch on or off. The server's answer decides what it shows, not the click.
- [ ] **Step 3: Page tests.** Portfolio: positions with Exit (confirm first), today's orders with Cancel, charges, net result. Safety: kill switch with a reason, the limits and any missing one, login state, last lake day, unknown orders with what to do next.
- [ ] **Step 4: Implement.** `npx vitest run src/features/workspace src/features/portfolio src/features/safety src/app` passes. Check in the browser at 1440 and 768 wide, light and dark. Commit `feat(ui): ticket, portfolio and safety`.

### Orders check (after step 7)

- [ ] `./check.sh` passes on `main`.
- [ ] On sample data: place a bracket from the ticket, see it fill, see it on Portfolio, exit it, and see charges and the net result.
- [ ] Place another, stop the server while it is open, start again: the position is still there and still protected.
- [ ] Kill switch on: a new order is refused with a reason, an exit still works.

---

## Part 4: Intraday Edge

### Task 16: Edge rules

**Files:** Fill in: `edge/{gates,sizing,evidence,mood,guardrails}.py`. Test: `tests/edge/test_{gates,sizing,evidence,mood,guardrails}.py`. Pure functions only: no files, no database, no clock.

**Interfaces:** Consumes: `edge/models.py`, `market/indicators.py`, `core/fees.py`. Produces: `evaluate`, `plan_position`, `default_plan`, `measure`, `market_mood`, `is_no_trade_day`, `guardrail_alerts`, `guess_catalyst`, as in Contracts.

- [ ] **Step 1: Gate tests**, a boundary table per gate. Each row is one value changed on a candidate that passes everything.

| Gate | Passes | Fails |
|---|---|---|
| 1 | average volume 100,000; spread 0.25%; bid quantity 3 × planned | 99,999; 0.26%; 2.9 ×; any value `nan`; missing volume; no order book seen, or one side of it empty (as in a stock locked at its circuit) |
| 2 | ATR 0.35% and 2.5% on 15m; 1.0% and 5.5% on daily | just outside each; missing |
| 3 | nothing flagged; free float unknown (warning only); −14.9% day | circuit prone true or unknown; T2T true or unknown; low free float true; −15% without corporate action checked |
| 4 | catalyst "Quarterly Results", news after the prior close, and `fresh_news_confirmed` ticked | catalyst "None"; no news; news before the prior close; the box not ticked |
| 5 | BUY with above VWAP, range broken upward with volume ≥ 1.2 ×, strength +0.65 | choppy; inside the range; volume 1.19 ×; +0.64; BUY with a downward break |

  A failure in gates 1 to 3 sets `auto_reject`. Missing data gives `passed=None` and `all_passed=False`. Warnings: price under 50; day change 10% or more and not confirmed; beta missing or under 1.0; free float unknown; ATR outside the 1.5% to 2% sweet spot is a note, not a warning.
- [ ] **Step 2: Sizing tests.** Capital 1,00,000, risk 1%, entry 500: stop 495 gives 183 shares with `gross_quantity` 200; stop 490 gives 94 with 100. Risk is clamped to 0.1% to 10%. Stop equal to entry raises `Refused`. `vectors/sizing.json` matches. Property test: for any valid input, loss at stop plus charges is at most the risk budget, and one more share would break it or break the order value cap.

  To make that last property true, find the largest quantity by stepping down from `floor(max_risk / risk_per_share)` one share at a time after a first estimate, not by 5% jumps. The old app jumps by 5% and stops at 181 and 91 for the two examples above. Where a vector differs this way, keep the old number in the test as `old_expected`, and assert ours is never smaller.
- [ ] **Step 3: Evidence tests.** VWAP status, opening range and breakout are measured on 5 minute bars made from the 1 minute bars, so results start at 09:30. The 15m ATR uses the earlier sessions plus today and is `None` with too few bars, with no simpler formula as a fallback. `measure` on recorded ITC sessions matches `vectors/indicators.json` for VWAP status, range high and low, breakout volume and 15m ATR. VWAP status needs 3 bars; above means price over VWAP and either 0.08% away or the last 3 closes above. A session with the 09:15 to 09:29 bars missing gives an unknown opening range. Zero median volume gives an unknown breakout volume. Breakout bars are the ones that start after the range ends. The breakout multiple is the highest volume among the last 6 bars that broke the range, divided by the session's median bar volume. The session day comes from the bars, so Friday's bars read on a Sunday say Friday. Pace is volume today divided by expected volume at the same minute, `None` if expected is zero. Circuit prone: limits 5% apart or less from the previous close, or price within 1% of a limit; no limits gives `None`. T2T: series `EQ` false, `BE` and `BZ` true, anything else `None`.
- [ ] **Step 4: Default plan tests.** Stop distance is the largest of 4 ticks, 1.5 × 15m ATR and 0.35 × daily ATR; without intraday data the larger of ₹1 and 0.5 × daily ATR. Target is 2 × the stop distance. All prices sit on the tick. SELL mirrors BUY. No price gives `None`.
- [ ] **Step 5: Mood and guardrail tests.** US move ±0.75% scores ±2, ±0.25% scores ±1; GIFT Nifty Positive or Negative ±1; crude Down +0.5, Up −0.5; dollar the same. 3 or more is Bullish, 1 or more Mildly Positive, −1.5 or less Bearish, else Flat. No trade day: owner's override, or candidates exist and none passes all five. Alerts: two or more watched stocks all in one industry; price under ₹50; up 10% or more; one trade using 99.5% or more of its own capital; all plans together above 1.5 × the largest capital among them; day change of −20% asks about a split or bonus. Catalyst words: `q1..q4, quarter, results, earnings, profit, ebitda, revenue, dividend, guidance` mean Quarterly Results; `fed, fomc, rbi, inflation, cpi, crude, tariff, us market, nasdaq, global` mean Global Cues; else Sector News.
- [ ] **Step 6: Implement**, one constants block per file with the names from the framework. `uv run pytest tests/edge -q` passes. Commit `feat(edge): gates, sizing, evidence and guardrails`.

### Task 17: Screener and heatmap

**Files:** Fill in: `edge/screener.py`, `api/routes/screener.py`, `api/wiring_screener.py`. Test: `tests/edge/test_screener.py`, `tests/api/test_screener.py`.

**Interfaces:** Consumes: `QuoteBook.snapshot`, `Lake.average_volume`, `Lake.pace_profile`, `Lake.high_low`, `services.universe`, Task 9's `wilder_atr`. Produces: `ScreenerService.view(tab)` with `ScreenerOut(as_of, session_day, stale, covered, total, nifty_change, rows, sectors)`.

- [ ] **Step 1: Tests.** `volume` sorts by volume; `atr` shows daily ATR% from the lake with the 1.5% to 2% range marked; `gap` sorts by the size of open against previous close, both ways; `shockers` sorts by pace, with the minutes used; `week52` lists stocks whose live price is within 1% of the high or low from `Lake.high_low`, and leaves out a stock with fewer than 252 sessions. A stock without a quote is left out and `covered` says how many of 500 we have. A sector's number is the average day change of its members with a price, and is `None` with none. Rows and sectors come from one snapshot. No field is named or valued like a buy signal. An unknown tab gives 422.
- [ ] **Step 2: Implement.** Work out average volume, pace, daily ATR and the 52 week high and low once per day in memory. `view` answers in under 200 ms for 500 stocks; assert under 1 second in the test. Tests pass. Commit `feat(edge): screener and heatmap`.

### Task 18: Desk, news and journal

**Files:** Fill in: `edge/{inputs,news,state,desk,journal}.py`, `api/routes/desk.py`, `api/wiring_desk.py`. Test: `tests/edge/test_{inputs,news,state,desk,journal}.py`, `tests/api/test_desk.py`.

**Interfaces:** Consumes: Task 16 functions, `ChartService.session_bars`, `Lake`, `MarketDataSource.daily_bars`, and `OrderStore.get` and `list` (read only; tests use a small fake store, because Task 14 is built at the same time). Produces: `DeskService`, `InputGatherer`, `NewsService`, `DeskStore` and `TradeJournal`, as in Contracts.

- [ ] **Step 1: State tests.** Saving with an old revision raises `StaleRevision` and changes nothing. State survives a new `DeskStore` on the same file. On a new trading day, the first `load` archives the old desk and starts a fresh one, except that active trades with a working order, `cooldown` and `last_loss_symbol` move over. Only `complete_reset` clears the cooldown: a loss logged on Friday still blocks Monday. Reading on a Sunday does not start a new day. The newest 14 archived days are kept.
- [ ] **Step 2: Desk tests.** Adding by hand without a source gives `Refused` `SOURCE_REQUIRED`. Adding a stock twice is a `Conflict`. `watch` measures again on the server, needs all five gates and refuses with the failed gate's reasons. A watched stock that fails a gate later stays on the list and shows the failure; `propose` checks again; a sixth stock gives `Conflict` `WATCHLIST_FULL`; a stock up 10% or more needs `chasing_confirmed`. The stored capital, the stored risk percent and `max_order_value` set the quantity. A request that sends measured values or status `ACTIVE_TRADE` is refused. A user answer can turn a restriction on but not off. Removing an active trade is refused. `view()` settles an `UNCERTAIN` candidate from its order: `OPEN`, `FILLED` or `CLOSED` makes it `ACTIVE_TRADE`; `REFUSED`, `NOT_PLACED` or `CANCELLED` puts it back on the watchlist; `UNKNOWN` leaves it. A watchlist candidate with a working desk order today that is not its stored `order_id` becomes `ACTIVE_TRADE` with that order.
- [ ] **Step 3: Input tests.** NIFTY and stock daily bars are fetched once per day per symbol. If Dhan fails, the missing parts are `None` and the gates fail closed. When `has_jump` is true for the stock's daily closes, `daily_bars` and `previous_bars` are empty, so ATR and beta show unknown. 15 candidates refresh with at most 15 history calls per minute.
- [ ] **Step 4: News tests** with recorded Yahoo replies through `httpx2`'s `MockTransport` (`https://query1.finance.yahoo.com/v1/finance/search?q=<symbol>.NS&newsCount=10&quotesCount=0`). Items keep headline, publisher, time in IST, link. Cached 10 minutes. A failure gives the stored items and a "news could not be loaded" flag. A typed item needs all four fields, an `http` or `https` link and a time not in the future. Only the stock symbol is sent out, nothing about the owner. For gate 4, `evaluate_now` passes on every typed item, and a fetched item only when its headline holds the symbol, the company name without "Ltd.", or the industry, in any case, for words of 3 letters or more. A newer headline about something else leaves gate 4 failed.
- [ ] **Step 5: Journal tests.** `followed_process` is required. A logged loss sets the cooldown in the same database write. `complete_reset` needs all five checks. A closed desk order offers a filled in draft entry in `DeskView.journal_drafts`, until it is saved. Statistics: win rate, average win and loss, payoff ratio, running total, split by process, catalyst and mood; no losses gives a payoff ratio of `None`.
- [ ] **Step 6: Implement.** Measured values are worked out on read and never saved. Watched symbols now include the desk's candidates. In sample mode `wire` gives `NewsService` a fetch that returns nothing, so no test touches the network. `uv run pytest tests/edge tests/api/test_desk.py -q` passes. Commit `feat(edge): desk, news and journal`.

### Task 19: Proposals

**Files:** Fill in: `edge/proposals.py`, `api/routes/proposals.py`, `api/wiring_proposals.py`. Test: `tests/edge/test_proposals.py`, `tests/api/test_proposals.py`.

**Interfaces:** Consumes: `DeskService.evaluate_now`, `mark_uncertain`, `mark_active`, `mark_released`, `OrderService.place_bracket`. Produces: `ProposalService`.

- [ ] **Step 1: Propose tests.** Refused when: not on the watchlist, any gate not passed (reasons included), cooldown on (423), already active, stop or target missing or on the wrong side. A good one returns a token, 5 minute expiry, the exact order and its size.
- [ ] **Step 2: Confirm tests.** Unknown or expired token is 403, used token 409. Gates are measured again; price moved more than 0.5% from the proposal is refused; stale price is refused. Two confirms at once send one order. The token is the order's client key, so a retry cannot send twice. Accepted marks the candidate active with the order id. Refused leaves it on the watchlist with the broker's words. Unknown marks the candidate `UNCERTAIN` with the order id until reconciliation decides, then active or back on the watchlist. If the app stops after sending and before marking, `DeskService.view()` finds the order again (Task 18), and the order service refuses a second order for the same stock.
- [ ] **Step 3: Release tests.** Release moves the candidate back, keeps the order id, and does not cancel the order.
- [ ] **Step 4: Implement**, tests pass, commit `feat(edge): propose and confirm`.

### Task 20: Edge page, routine, screener, heatmap

**Files:** Fill in: `frontend/src/features/edge/EdgePage.tsx`. Create: `frontend/src/features/edge/{RoutineTab,ScreenerTab,Heatmap,NoTradeBanner}.tsx`, `frontend/src/features/edge/useDesk.ts`, `frontend/src/api/mocks/edge.ts`. Test: `*.test.tsx` beside each.

**Interfaces:** Consumes: `GET /desk`, `PATCH /desk`, `POST /desk/candidates`, `GET /screener`, the shared components, the placeholders `DeskTab` and `JournalTab`. Produces: `useDesk()`, the desk query on key `["desk"]` plus one `write(route, body)` that adds `revision`, stores the returned desk, and on `STALE_REVISION` reloads and says "This desk was changed in another tab. We loaded the latest version."

- [ ] **Step 1: Page and hook tests.** Four tabs: Routine, Screener, Desk, Journal. The tab is in the address. The disclaimer from `docs/framework.md` is at the top. The stale revision case above.
- [ ] **Step 2: Routine tests.** Six steps with their saved ticks, macro inputs, and the mood from the server. Step 2 can add a market event (time and text) through `PATCH /desk`. The no trade banner reads "Cash Is a Position — No-Trade Day".
- [ ] **Step 3: Screener tests.** Tabs Volume, ATR %, Gap, Volume Shockers, 52 week. Rows can be ticked and imported. The tab shows how many of 500 have a price. Nothing on it says buy. The heatmap header and tiles use the same reply.
- [ ] **Step 4: Implement.** No rules in the browser: it shows what the server returns. `npx vitest run src/features/edge` passes. Check the page in the browser as in Task 11. Commit `feat(ui): edge page, routine and screener`.

### Task 21: Desk cards

**Files:** Fill in: `frontend/src/features/edge/DeskTab.tsx`. Create: `frontend/src/features/edge/{CandidateCard,GateList,PlanEditor,SizeCompare,ProposeDialog,ResetChecklist}.tsx`, `frontend/src/api/mocks/desk.ts`. Test: `*.test.tsx` beside each.

**Interfaces:** Consumes: the desk and proposal routes, `POST /desk/size`, `useDesk`, the shared components. Produces: nothing for others.

- [ ] **Step 1: List tests.** Raw candidates sit under "Raw Candidates — Do Not Trade Yet", separate from "Watchlist (Monitor Only)" and "Active Trade (Strategy Triggered)". Adding by hand requires a catalyst or filter source and warns about Telegram and WhatsApp tips. The sixth watch attempt shows the server's cap message.
- [ ] **Step 2: Card tests.** Each gate shows pass, fail or unknown with its reasons. A card lists its news, with a form to type a news item, a catalyst choice, and one checkbox per `Attestations` field. The gate 4 checkbox asks "Is this information actually new, or has the stock already priced it in?" and saves `fresh_news_confirmed`. Plan, capital and risk percent are edited on the card and saved through `PATCH`. `SizeCompare` shows tight and wide stops side by side with the same rupee risk.
- [ ] **Step 3: Propose tests.** Propose is only enabled when the server says all gates pass. The window counts down 5 minutes and then locks. The confirm button is locked while sending. An uncertain candidate says "We do not know yet if this order reached the broker. Do not send it again." After a logged loss the reset checklist covers the propose button until complete.
- [ ] **Step 4: Implement**, tests pass, check in the browser, commit `feat(ui): desk cards`.

### Task 22: Journal tab

**Files:** Fill in: `frontend/src/features/edge/JournalTab.tsx`. Create: `frontend/src/features/edge/{JournalForm,JournalCharts}.tsx`, `frontend/src/api/mocks/journal.ts`. Test: `*.test.tsx` beside each.

**Interfaces:** Consumes: `GET /journal`, `POST /journal`, `GET /journal/stats`, and `journal_drafts` from `GET /desk`, read with its own query on key `["desk"]` because Task 20 is built at the same time. Produces: nothing for others.

- [ ] **Step 1: Tests.** The form requires "Did I follow my stock selection process?". A draft fills the form and is not saved until that question is answered. It shows win rate, average win and loss, payoff ratio, the running total (`lightweight-charts`), and the splits by process, catalyst and mood (plain HTML bars, no new library). No losses shows "No losses yet", not a number. An empty journal shows the empty state.
- [ ] **Step 2: Implement**, tests pass, check in the browser, commit `feat(ui): journal`.

### Task 23: Dashboard

**Files:** Modify: `frontend/src/features/dashboard/DashboardPage.tsx`. Create: `frontend/src/api/mocks/dashboard.ts`. Test: `frontend/src/features/dashboard/DashboardPage.test.tsx`.

**Interfaces:** Consumes: `/status`, `/quotes`, `/portfolio`, `/desk`, the shared components.

- [ ] **Step 1: Page tests.** NIFTY, BANKNIFTY, market mood, today's result, open positions, desk counts. Each part links to its page. One failed request leaves the other parts working.
- [ ] **Step 2: Implement.** `npx vitest run src/features/dashboard` passes. Check in the browser. Commit `feat(ui): dashboard`.

### Edge check (after step 8)

- [ ] `./check.sh` passes on `main`.
- [ ] `TRADEX_DATA_SOURCE=sample uv run tradex serve` opens every page with no console errors.
- [ ] Walk the routine once by hand: screener, import, news, watch, propose, confirm, position, close, journal.
- [ ] Finish the README: daily use, and running the evening sync at a different time than the old app.

---

## Part 5: whole app check

### Task 24: End to end tests and demo days

**Files:** Create: `frontend/e2e/{desk,orders,safety}.spec.ts`, `frontend/playwright.config.ts`, `reference-data/sample/{active_day,no_trade_day}.json`. Modify: `check.sh` (adds `./check.sh e2e`, so the plain run stays short), `frontend/package.json`, `frontend/package-lock.json`.

- [ ] **Step 1: Demo files** from `docs/framework.md` section 4. Active day: US +1.2%, crude down, GIFT Nifty positive, a made up private bank up 4% on results that passes 5 of 5, two bank peers, and a made up textile stock up 12% with 25,000 average volume that is rejected. No trade day: flat cues, no news, nothing passes gates 4 and 5. Made up names, so nobody mistakes them for advice. A test picks a file with `TRADEX_SAMPLE_SCENARIO` and a time of day with `TRADEX_SAMPLE_AT`.
- [ ] **Step 2: `desk.spec.ts`.** Screener, import, news, watch, propose, confirm, position appears, price reaches the target (`TRADEX_SAMPLE_AT` is one minute before the bar that does it, so the wait is about a minute), position closes, journal draft saved, statistics change. Then log a loss and see proposals blocked until the checklist is done. The no trade day shows the banner.
- [ ] **Step 3: `orders.spec.ts`.** Ticket order to exit. A stop below 1 tick is refused with a reason. Double click sends one order. Restarting the server keeps the position.
- [ ] **Step 4: `safety.spec.ts`.** Kill switch blocks a new order but not an exit. Two tabs: the older one resyncs. Server stopped: the strip says "Not connected".
- [ ] **Step 5: Nothing left behind.** No `raise NotReady` is left outside `Services.need`, and no page says "Not built yet". A test greps for both.
- [ ] **Step 6:** Each test starts its own server with `tradex serve --port` on a free port and a temp home. `./check.sh e2e` passes three times in a row. Commit `test: end to end`.

### Task 25: Compare with the old app, then a market day

**Files:** Create: `backend/tools/compare_old.py`, `docs/market-day-checklist.md`.

- [ ] **Step 1: Compare numbers.** For 10 Nifty stocks on the same finished session, compare VWAP, opening range, 15m ATR, daily ATR, beta, day change and volume pace with the old app. Work out the old values offline, by calling the old pure functions with `OLD/.venv/bin/python -B` on the same lake bars, the way `freeze_vectors.py` does. Call no route on port 8000. Print a table with old, new, difference and reason. Expected: price measures within 0.1%, others within 2%, or a written reason. One reason is known now: the old app feeds 15 minute bars into its VWAP and breakout rules and we use 5 minute bars, so those can differ a little.
- [ ] **Step 2: Compare fees and sizes** for 20 trades. Expected: fees within ₹0.01.
- [ ] **Step 3: Owner gate.** Run the real Dhan check from the market check, if it has not been done.
- [ ] **Step 4: Market day with the owner**, from Monday 28 December 2026. Checklist: prices keep moving and match the broker's own screen; no rate limit errors in the log while the old app is also running; at least one paper trade through the desk and one through the ticket; put the laptop to sleep for 5 minutes and wake it; 15:15 square off; evening sync at a time when the old app is not syncing; journal entry. Write down every surprise.
- [ ] **Step 5: Fix what was found**, `./check.sh` passes, commit `docs: market day results`. The owner decides what comes next.

### Whole app check (after step 10)

- [ ] `./check.sh` and `./check.sh e2e` pass on `main`.
- [ ] The comparison table and the market day notes are in `docs/`.
- [ ] The owner decides what comes next. The order for later modules is in section 4 of the design.

---

**Not in this plan:** stopping the old app, moving other programs off port 8000, and live orders. Those need their own short plan after a week of clean paper sessions. The later modules (tick stream, backtesting, strategies, research, options, brain, agent chat) each get their own design and plan; section 4 of the design shows where they fit.
