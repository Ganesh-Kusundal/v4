# Vibe-Trading Integration Runbook (Phase 1, Read-Only)

## Purpose

Reproducibly bootstrap the local Vibe-Trading reference clone and smoke-test TradeX's read-only MCP/agent surface. This is a reference integration path: Vibe-Trading is not a workspace dependency and no order-capable tools are exposed.

## Safety boundaries

- **Read-only only.** TradeX MCP tools exposed in Phase 1/2 are `backtest`, `list_strategies`, and `market_history`. There are **no** order placement, modification, cancellation, kill-switch, or live-toggle tools.
- **No workspace coupling.** `vibe-trading/` is a local reference clone; it is not a uv workspace member and must not be imported by workspace packages.
- **No destructive reset by default.** The bootstrap script refuses to discard local changes unless `--reset` is explicitly passed.
- **No secrets in repo.** Keep broker/API credentials in `.env.local` or environment variables; never commit Vibe-Trading config secrets.

## 1. Bootstrap the Vibe-Trading reference clone

Pinned reference:

- URL: `https://github.com/HKUDS/Vibe-Trading.git`
- Pinned Phase 1 commit: `25c89a0aa21d72d9eb2303c14f6c1524dd8aed1e`

```bash
# From repo root
./scripts/bootstrap_vibe_trading.sh
```

Behavior:

- Clones to `<repo>/vibe-trading` if missing (idempotent).
- If the directory exists, verifies origin and checks out the pinned ref without deleting the directory.
- Refuses to discard local changes by default; pass `--reset` only when you intentionally want a clean detached checkout.

Useful overrides:

```bash
./scripts/bootstrap_vibe_trading.sh --dir /path/to/vibe-trading
./scripts/bootstrap_vibe_trading.sh --ref <commit-or-ref>
./scripts/bootstrap_vibe_trading.sh --reset   # explicit destructive local reset/clean
```

Verify:

```bash
git -C vibe-trading rev-parse HEAD
# expected: 25c89a0aa21d72d9eb2303c14f6c1524dd8aed1e (or the ref you requested)
```

## 2. MCP tool name mapping

The Phase 1 design spec uses conceptual names; the actual TradeX MCP tool names are:

| Conceptual name (spec) | Actual MCP tool name | Purpose | Source of truth |
|---|---|---|---|
| `strategies.list` | `list_strategies` | List registered strategy IDs | `tradex_strategy.extensions` / strategy registry |
| `backtest.run` | `backtest` | Deterministic backtest over a datalake window | `tradex_replay.backtest.BacktestEngine` |
| `market.history` | `market_history` | Read-only OHLCV history window from datalake | `tradex_market_data.window_loader` |

Not exposed in Phase 1 (by design): `market.quote`, `instruments.resolve`, `account.snapshot`, and **any** order-capable tool (`place_*`, `modify_*`, `cancel_*`, `kill_*`, `live_*`).

## 3. Agent/MCP smoke tests

Run the read-only agent contract tests:

```bash
uv run --no-sync python -m pytest \
  interfaces/tests/test_agent_tools.py \
  interfaces/tests/test_agent_server.py \
  interfaces/tests/test_agent_safety.py -q
```

These tests cover tool allowlist/safety, schema validation, JSON-RPC dispatch, and read-only behavior.

## 4. Stdio MCP smoke

The MCP server speaks JSON-RPC 2.0 over stdio, one message per line. Start it with:

```bash
uv run --no-sync python -m tradex_interfaces.agent_bridge
```

### Initialize

Send:

```json
{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"smoke","version":"0"}}}
```

Expect: response with `serverInfo.name == "tradex-agent"`, `protocolVersion`, and `capabilities.tools`.

### tools/list

Send:

```json
{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}
```

Expect: exactly the read-only allowlist tools - `backtest`, `list_strategies`, `market_history`. Confirm no order-capable names appear.

### tools/call (read-only examples)

List strategies:

```json
{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"list_strategies","arguments":{}}}
```

Market history (requires datalake data for the requested symbol/window; missing data returns a tool error, not an order side effect):

```json
{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"market_history","arguments":{"symbol":"RELIANCE","exchange":"NSE","interval":"1D","start":"2026-01-01","end":"2026-01-10"}}}
```

Backtest (requires datalake data and a registered strategy; missing data/strategy returns a tool error):

```json
{"jsonrpc":"2.0","id":5,"method":"tools/call","params":{"name":"backtest","arguments":{"strategy":"<registered_strategy_id>","symbol":"RELIANCE","exchange":"NSE","interval":"1D","start":"2026-01-01","end":"2026-01-10"}}}
```

### One-shot local smoke command

This smoke checks protocol shape and confirms only read-only tools are advertised. It does not require datalake data.

```bash
printf '%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"smoke","version":"0"}}}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}' \
  '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"place_order","arguments":{}}}' \
| uv run --no-sync python -m tradex_interfaces.agent_bridge
```

Expected:

- `id=1` returns server info/capabilities.
- `id=2` returns `tools` containing only `backtest`, `list_strategies`, `market_history`.
- `id=3` returns `isError: true` for `place_order` (order-capable names are denied at the MCP boundary).

## 5. Troubleshooting

- **`uv run --no-sync ...` fails with missing deps:** run the repo's standard environment setup; this runbook uses `--no-sync` to avoid mutating the environment during smoke checks.
- **`market_history`/`backtest` tool errors about missing data:** provide a symbol/window present in the local datalake, or use the protocol-only smoke above. Do not fabricate data.
- **Unexpected tool in tools/list:** treat as a safety regression; run `interfaces/tests/test_agent_safety.py` and do not expose externally.
- **Bootstrap refuses existing checkout changes:** inspect `git -C vibe-trading status`; re-run with `--reset` only if discarding local changes is intentional.
