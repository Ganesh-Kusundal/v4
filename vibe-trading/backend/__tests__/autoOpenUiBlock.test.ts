import assert from "node:assert/strict";
import test from "node:test";
import { buildAutoOpenUiBlockFromTools, hasOpenUiFence } from "../../shared/openuiSpec.ts";

test("hasOpenUiFence detects openui and openui-lang fences", () => {
  assert.equal(hasOpenUiFence("text\n```openui-lang\nroot = Col([])\n```"), true);
  assert.equal(hasOpenUiFence("text\n```openui\nroot = Col([])\n```"), true);
  assert.equal(hasOpenUiFence("```ts\nconst x = 1;\n```"), false);
  assert.equal(hasOpenUiFence("plain markdown table"), false);
});

test("buildAutoOpenUiBlockFromTools emits CandlestickWidget(3M) for TCS get_history with days=65", () => {
  const block = buildAutoOpenUiBlockFromTools([
    {
      tool: "get_history",
      status: "ok",
      arguments: { symbol: "TCS", days: "65" },
    },
  ]);

  assert.ok(block.startsWith("```openui-lang\n"));
  assert.ok(block.includes('root = Col([chart1], "md")'));
  assert.ok(block.includes('chart1 = CandlestickWidget("TCS", "3M", "1d", 400)'));
});

test("buildAutoOpenUiBlockFromTools infers 3M range from 3-month start_date/end_date span", () => {
  const block = buildAutoOpenUiBlockFromTools([
    {
      tool: "get_history",
      status: "ok",
      arguments: { symbol: "TCS", start_date: "2026-09-01", end_date: "2026-12-04" },
    },
  ]);

  assert.ok(block.includes('chart1 = CandlestickWidget("TCS", "3M", "1d", 400)'));
});

test("buildAutoOpenUiBlockFromTools emits OptionsChainWidget and BacktestSummaryWidget", () => {
  const block = buildAutoOpenUiBlockFromTools(
    [
      { tool: "get_options_chain", status: "ok", arguments: { ticker: "NIFTY" } },
    ],
    "run_20261206_abc",
  );

  assert.ok(block.includes('root = Col([chain1, bt1], "md")'));
  assert.ok(block.includes('chain1 = OptionsChainWidget("NIFTY")'));
  assert.ok(
    block.includes('bt1 = BacktestSummaryWidget("run_20261206_abc", ["metrics", "equity", "drawdown"])'),
  );
});

test("buildAutoOpenUiBlockFromTools ignores failed calls and non-chart tools", () => {
  const block = buildAutoOpenUiBlockFromTools([
    { tool: "get_history", status: "error", arguments: { symbol: "TCS", days: "65" } },
    { tool: "get_market_news", status: "ok", arguments: { topic: "india" } },
  ]);

  assert.equal(block, "");
});
