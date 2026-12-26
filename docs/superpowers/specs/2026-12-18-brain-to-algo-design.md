# Brain to algo: Claude saves a rule-set file, the paper server runs it

Date: 2026-12-18. Builds on `2026-12-17-strategy-brain-design.md`.

## 1. Intent

The owner wants the "brain file → Claude → strategy file → deploy → runs on
server" flow, on this platform instead of a broker's cloud:

1. A Claude session (Claude Code or Claude Desktop) connects to our MCP server
   `tradex-agent`.
2. Claude reads what the Strategy Brain learned (scorecards, diagnostics, tried
   ideas) and pulls data through the existing MCP tools.
3. Claude saves a **rule-set file**: an existing strategy plus settings from
   the fixed menu (`tradex_domain.rule_set.RuleSet`), with the symbols and
   timeframe to trade.
4. The owner starts the paper server naming that file. The server trades it on
   paper orders.

Why: the brain's results are only readable in Brain Lab today, and a rule set
it finds cannot trade anywhere. This closes that gap without letting model
output run as code.

## 2. Goals, non-goals, anti-goals

Goals
- Claude can read brain runs and save, list, read and validate rule-set files
  through MCP.
- A saved file can be loaded by `tradex serve` at start and trades on paper
  exactly as the brain's backtest composes it: inner strategy per instrument →
  `RuleGate` → `SquareOff`.
- Live mode refuses a rule set that has no passing validation report for its
  exact content.

Non-goals
- No Python strategy files written by a model (a later project, behind human
  review).
- No hot deploy into a running session. Deploy is a server start.
- No cloud hosting, no Brain Lab screen for rule-set files, no scheduler.
- No change to how brain runs adopt versions.

Anti-goals (a build that does these has failed even if it works)
- An MCP client can start, stop or change trading. It must only write files
  and run backtests.
- A file edited after validation still counts as validated.
- A rule set validated on one timeframe trades on another.
- A file written through MCP can set capital, drawdown limit or any risk limit.

## 3. Constraints (found in the code, verified 2026-12-18)

- `RuleGate` (`strategy/src/tradex_strategy/core/rule_gate.py`) is used only
  by the backtest (`agent/src/tradex_agent/brain_runs.py::make_run_fn`). Its
  docstring says it handles live clocks, but nothing live constructs it.
- The live boot picks strategy instances in
  `runtime/src/tradex_runtime/startup.py::_select_strategy_instances`, which
  returns the list the pipeline registers. That is the insertion point.
- The composition helper `_PerInstrument` lives in the `agent` package, and
  `runtime` must not import `agent`. `runtime` may import `application`
  (it already does) and `strategy`.
- **A live session aggregates ticks into 1-minute bars only**
  (`wire_bar_aggregation(bus, tape, Timeframe.M1, ...)`). Brain runs default
  to 5m.
- Paper mode wires strategies only when `auto_register_examples` is on; live
  mode wires exactly `TRADEX_STRATEGY_IDS` and refuses unknown ids.
- `ValidationReportStore.is_promotable(strategy_id)` is the existing "passed"
  answer. The brain's default store is
  `default_runtime_dir()/brain/brain.sqlite`.
- `tradex-agent` documents `ALLOWED_TOOL_NAMES` as a read-only allowlist and
  has an order-capability guard (`is_order_capable_name`). The new save tool
  writes a file; it is the first tool that writes anything.
- The session's bar tape is `cfg.feed_instruments`.
- Import contracts: `.venv/bin/lint-imports` must stay 15 kept / 0 broken.

## 4. Approaches

1. **Load at start (chosen by the owner).** The owner names saved rule sets
   when starting the server; a loader builds the gated strategies at boot.
   Smallest build, and only the owner can switch trading on. Cost: a restart
   per deploy.
2. Hot deploy. A tool adds the rule set to the running session. Closest to the
   reference picture, but mid-session registration is unverified, indicators
   start cold mid-day, and an MCP client could start trading.
3. Deploy from the brain ledger. Trade a run's adopted version. No new store,
   but no standalone file, which is what the owner asked for.

The owner also decided: **paper is open, only live is gated.** A saved rule
set may run on paper without a passing validation; live requires one.

## 5. Design

### 5.1 The rule-set file

One JSON file per rule set under
`default_runtime_dir()/brain/rule_sets/<name>.json` (my call; see section 7).

```json
{
  "name": "tcs-trend-v1",
  "rule_set": { "...": "the RuleSet fields, as the ledger already stores them" },
  "symbols": ["TCS"],
  "timeframe": "5m",
  "note": "free text from the author, never read by code",
  "source": { "run_id": "run3-002bd59f", "version": 2 }
}
```

- `name`: lowercase letters, digits and `-`, 3 to 40 characters. It is the
  file name; nothing else from the caller reaches a path.
- `rule_set` is parsed with the existing `RuleSet` constructor, so every menu
  rule applies and an invalid file is refused on save and on load.
- `symbols`: 1 to 10 NSE symbols, each known to `load_universe('nifty500')`.
- `timeframe`: `1m`, `5m` or `15m`.
- `source` is optional and informational.
- Unknown keys are refused. There is no field for capital, drawdown or risk
  limits; `risk_fraction` stays inside `rule_set` as today.
- **Files are immutable.** Saving an existing name is refused. A changed idea
  is a new name.
- The file's identity is `ruleset:<name>@<hash>`, where `<hash>` is the first
  12 hex characters of the SHA-256 of the canonical JSON of
  `{rule_set, symbols, timeframe}`. `note`, `source` and `name` are outside
  the hash.

One module owns read, write, validate and hash. It sits where both `agent`
and `runtime` may import it (builder picks the package that satisfies the
import contracts; `application` is the expected home).

### 5.2 MCP tools (in `tradex-agent`)

| Tool | Does | Writes |
|---|---|---|
| `brain_list_runs` | runs in the brain ledger with state | no |
| `brain_get_run` | one run: versions, per-slice scorecards, diagnostics rows, tried ideas, final report | no |
| `rule_set_save` | validates and writes a new file; returns its identity | one file |
| `rule_set_list` / `rule_set_get` | saved files with identity and latest validation status | no |
| `rule_set_validate` | runs the six-criterion gate on a saved file over lake bars, stores the report under the file's identity | one report row |

- The brain read tools return what the ledger's read methods return
  (`BrainLedger.list_runs`, `get_run`, `versions`, `cycles`, `proposals`,
  `tried`); they do not re-derive anything.
- `rule_set_validate` runs the six-criterion gate on **the file's exact rule
  set, parameters frozen**: the walk-forward's per-fold "optimize" step
  returns the file's `params` instead of searching, so every out-of-sample
  number describes the settings that would trade. The trial statistics and
  the parameter-stability criterion are still computed over the strategy's
  grid as `tradex-brain validate` computes them. A pass means "these settings passed", not "re-tuning
  this strategy passed". Arguments: `name`, `from`, `to`; symbols and
  timeframe come from the file. It runs synchronously (a 3.5-year
  single-symbol 5m brain run measured 3.7 s wall on 2026-12-17).
- The report is stored in the brain's own store
  (`default_runtime_dir()/brain/brain.sqlite`) under the file's identity as
  its strategy id. The MCP server never writes to the session's journal.
- None of the tools is order-capable, and none can start a server. The
  allowlist comment is updated to say what the two writing tools write.
- The validation verdict is never read from the file. It is read from the
  report store by identity, so an edited file has a new hash and no report.

### 5.3 The loader (deploy at start)

- New config field: rule-set names for this session, from the environment
  variable `TRADEX_RULE_SETS` (comma separated), next to `TRADEX_STRATEGY_IDS`.
- At boot, for each name, the loader reads and validates the file, then builds
  one strategy instance with strategy id `ruleset:<name>@<hash>`:
  per-instrument inner strategies (default parameters with the file's
  `params` on top) → `RuleGate(inner, rule_set)` → `SquareOff(gate, 15:00,
  interval)`. This is the composition `make_run_fn` uses; the shared pieces
  (`_PerInstrument`, the parameter merge) move to a package both sides may
  import, and the backtest keeps using the same code.
- The instance is appended to the list `_select_strategy_instances` returns.
- **A session with rule sets trades only rule sets.** In paper mode, naming
  any rule set turns the example strategies off for that session (the gate
  reads the account's position per symbol, so a second strategy on the same
  symbol would corrupt it). In live mode, boot refuses when both
  `TRADEX_STRATEGY_IDS` and `TRADEX_RULE_SETS` are set; `TRADEX_RULE_SETS`
  alone satisfies "the operator named what trades", rule-set ids skip the
  known-strategy check, and naming neither still refuses as today.
- **Sizing.** The session has one sizer (`cfg.risk.risk_fraction`), and the
  backtest sized with the file's `risk_fraction`. Boot refuses a rule set
  whose `risk_fraction` differs from the session's configured value, or when
  the session has none configured, with a message naming both values. The
  file never changes the session's sizing.
- **Timeframe.** The session publishes 1-minute bars. For a 5m or 15m rule
  set the loader puts a roll-up in front of the strategy: it collects closed
  1m bars per instrument and passes one closed N-minute bar on. The bar must
  be field-for-field what the lake reader builds for the backtest
  (`market_data/.../window_loader.py`, the bucket aggregation): bucket start
  as timestamp, the N-minute timeframe, and **only complete buckets** — a
  bucket missing any 1-minute bar it needs is dropped, never padded. The
  bucket is emitted when its last minute's bar arrives (09:19 for the 09:15
  bucket), so the strategy acts at the bucket's close as in the backtest. The
  strategy never sees a 1m bar or an unfinished bucket. A 1m rule set needs
  no roll-up.
- **Boot refuses, with a message naming the file,** when: the file is missing
  or invalid; a symbol is not in the session's feed instruments (message says
  to add it to `TRADEX_FEED_INSTRUMENTS`); two loaded rule sets share a
  symbol; or the mode is live and the report store has no passing report for
  the file's identity.
- The live check opens the brain store read-only and asks
  `is_promotable(identity)`. The identity's hash covers rule set, symbols and
  timeframe, so a report can only ever vouch for the exact file. The gate's
  own criteria (out-of-sample span of at least 90 days, at least 100 round
  trips) are the only window requirement; there is no maximum report age in
  this build, and boot logs the report's date.
- The trading-status surface reads promotion status for `ruleset:` ids from
  the same brain store.
- Pause, resume and stop work through the existing `StrategyRegistry`, since
  the instance is registered like any other.
- The engine's existing sizing and every session risk limit apply unchanged.

### 5.4 What the owner does

```
# in a Claude session with the tradex-agent MCP server connected
"read brain run run3, propose a rule set for TCS, save it as tcs-trend-v1, validate it"

# then, to trade it on paper
TRADEX_RULE_SETS=tcs-trend-v1 tradex serve --orders paper --data auto ...
```

The trading status surface lists the strategy as `ruleset:tcs-trend-v1@…`
with its promotion status read from the report store.

## 6. Tests the build must have

- File: invalid rule set, unknown key, bad name (`../x`, upper case, 41
  characters), unknown symbol, 11 symbols, and saving an existing name are all
  refused; the hash ignores `note` and changes with any of rule set, symbols
  or timeframe.
- MCP: each tool through `handle_request`; `rule_set_save` cannot write
  outside the rule-set folder; `rule_set_validate` on a real-engine synthetic
  lake stores a report under the identity; the tools are not order-capable.
- Loader: paper boot with one rule set registers one strategy with the
  identity id; each refusal case; live boot refuses without a passing report
  and accepts with one; an edited file (new hash) is refused in live.
- Parity: on the same synthetic 1m tape, the live composition with roll-up
  produces the same entries and gate skips as the backtest composition fed
  the 5m bars built from that tape.
- Roll-up: a bucket with a missing 1m bar is dropped, the first bucket of the
  day, and the last bucket before 15:00.
- `lint-imports` 15 kept / 0 broken.

## 7. Calls I made (not the owner's decisions)

- Files live in the runtime directory, not the git tree. Cost if wrong: move
  one folder constant.
- Files are immutable; a change is a new name.
- Up to 10 symbols per file and three timeframes.
- `rule_set_validate` is synchronous. If it proves slow on many symbols, it
  becomes a brain-worker job.
- 5m and 15m rule sets get a roll-up rather than being refused. This is the
  riskiest part of the build; the alternative is to allow only 1m files.
- Two rule sets may not share a symbol in one session.
- A session with rule sets trades only rule sets (no examples beside them in
  paper; not combinable with `TRADEX_STRATEGY_IDS` in live).
- A rule set's `risk_fraction` must equal the session's; boot refuses a
  mismatch rather than sizing differently from what was validated.
- Validation freezes the file's parameters, so a pass vouches for the exact
  settings. Cost if wrong: one function argument; the alternative is the
  per-fold search `tradex-brain validate` does today.
- Live reads the pass from the brain store; a report never expires. Cost if
  wrong: a years-old pass can still unlock live for an unchanged file.
- Strategies start with cold indicators at boot, like every existing live
  strategy. The builder checks whether the session offers a history warm-up
  and uses it if it exists; it does not build one.

## 8. Left to the builder

- Which package holds the shared file module and composition helper, within
  the import contracts.
- The roll-up's shape (wrapper strategy or bar transformer).
- Exact tool argument schemas, following the existing tool definitions.
- Whether `rule_set_validate` needs the worker lock on the brain store.

## 9. Open after this build

- Hot deploy, Python strategy files, a Brain Lab screen for rule sets.
- The earlier open decision "should the brain's report store be the paper
  journal" still stands; live gating here reads the brain store.
