import { describe, expect, it } from "vitest";
import { promptExceedsLimit } from "../chatPrompt";

describe("chat request length", () => {
  it("counts Unicode code points", () => {
    const prompt = "📈";
    const length = Array.from(prompt).length;
    expect(promptExceedsLimit(prompt, length)).toBe(false);
    expect(promptExceedsLimit(prompt, length - 1)).toBe(true);
  });
});
