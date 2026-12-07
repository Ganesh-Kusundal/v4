import { describe, it } from "vitest";
import assert from "node:assert/strict";
import { parseHybridMessage } from "../parseHybridMessage.ts";

describe("parseHybridMessage", () => {
  it("returns empty array for empty input", () => {
    assert.deepEqual(parseHybridMessage(""), []);
  });

  it("returns a single markdown segment for plain markdown without fences", () => {
    const input = "# Portfolio Summary\n\nSharpe ratio is **1.82** with low drawdown.";
    assert.deepEqual(parseHybridMessage(input), [
      { kind: "markdown", text: input },
    ]);
  });

  it("keeps non-OpenUI fences like ts and python inside markdown", () => {
    const input = [
      "Here is an example:",
      "",
      "```ts",
      "const sharpe = 1.82;",
      "```",
      "",
      "And Python:",
      "",
      "```python",
      "def calc():",
      "    return 42",
      "```",
      "",
      "```json",
      '{"ok": true}',
      "```",
      "",
      "```",
      "plain fence",
      "```",
    ].join("\n");

    assert.deepEqual(parseHybridMessage(input), [
      { kind: "markdown", text: input },
    ]);
  });

  it("parses complete openui and openui-lang blocks mixed with prose", () => {
    const input1 = [
      "Before widget.",
      "",
      "```openui",
      'root = Card("Summary", [badge])',
      'badge = Badge("Bullish", "positive")',
      "```",
      "",
      "After widget.",
    ].join("\n");

    assert.deepEqual(parseHybridMessage(input1), [
      { kind: "markdown", text: "Before widget.\n\n" },
      {
        kind: "openui",
        code: 'root = Card("Summary", [badge])\nbadge = Badge("Bullish", "positive")',
        complete: true,
      },
      { kind: "markdown", text: "\nAfter widget." },
    ]);

    const input2 = [
      "Scenario sensitivity:",
      "  ```OPENUI-LANG   ",
      '$vol = 0.2',
      'root = Slider($vol, 0.05, 0.6, 0.05, "Vol")',
      "  ```  ",
    ].join("\n");

    assert.deepEqual(parseHybridMessage(input2), [
      { kind: "markdown", text: "Scenario sensitivity:\n" },
      {
        kind: "openui",
        code: '$vol = 0.2\nroot = Slider($vol, 0.05, 0.6, 0.05, "Vol")',
        complete: true,
      },
    ]);
  });

  it("parses multiple openui blocks in a single message and omits whitespace-only markdown", () => {
    const input = [
      "First section:",
      "```openui",
      'root = Badge("One", "neutral")',
      "```",
      "",
      "```openui-lang",
      'root = Badge("Two", "warning")',
      "```",
      "Closing notes.",
    ].join("\n");

    assert.deepEqual(parseHybridMessage(input), [
      { kind: "markdown", text: "First section:\n" },
      { kind: "openui", code: 'root = Badge("One", "neutral")', complete: true },
      { kind: "openui", code: 'root = Badge("Two", "warning")', complete: true },
      { kind: "markdown", text: "Closing notes." },
    ]);
  });

  it("marks an unclosed streaming openui-lang block as incomplete", () => {
    const input = [
      "Streaming interactive card:",
      "",
      "```openui-lang",
      'root = Col([title, s])',
      's = Slider($r, 0, 10, 1, "Rate',
    ].join("\n");

    assert.deepEqual(parseHybridMessage(input), [
      { kind: "markdown", text: "Streaming interactive card:\n\n" },
      {
        kind: "openui",
        code: 'root = Col([title, s])\ns = Slider($r, 0, 10, 1, "Rate',
        complete: false,
      },
    ]);
  });

  it("does not split on openui tag nested inside a 4-backtick markdown fence", () => {
    const input = [
      "Documentation:",
      "````markdown",
      "```openui",
      'root = Badge("Example")',
      "```",
      "````",
    ].join("\n");

    assert.deepEqual(parseHybridMessage(input), [
      { kind: "markdown", text: input },
    ]);
  });
});
