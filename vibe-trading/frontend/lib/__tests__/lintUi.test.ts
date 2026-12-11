import { execFileSync } from "node:child_process";
import { describe, expect, it } from "vitest";
import { fileURLToPath } from "node:url";
import path from "node:path";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../..");

describe("W4E lint gate (frontend/lint-ui.mjs)", () => {
  it("passes: transport containment, T4 error shape, no wire-field arithmetic, no hand wire types", () => {
    const out = execFileSync("node", ["frontend/lint-ui.mjs"], {
      cwd: root,
      encoding: "utf8",
    });
    expect(out).toContain("lint-ui: clean");
  });
});
