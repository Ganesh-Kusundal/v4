import { vi } from "vitest";
import en from "../locales/en.json";

// ── helpers ────────────────────────────────────────────────────

/** Check whether a dot-separated path exists in a nested object. */
function hasPath(obj: Record<string, unknown>, path: string): boolean {
  const parts = path.split(".");
  let current: unknown = obj;
  for (const part of parts) {
    if (current === null || current === undefined || typeof current !== "object") return false;
    if (!(part in (current as Record<string, unknown>))) return false;
    current = (current as Record<string, unknown>)[part];
  }
  // Terminal must be a leaf (not a branch object), matching collectKeys'
  // definition of a key. Without this, a locale that restructures a leaf
  // into a nested object (or vice-versa) passes silently.
  if (current !== null && typeof current === "object" && !Array.isArray(current)) return false;
  return true;
}

// ── English only ───────────────────────────────────────────────

describe("i18n language", () => {
  it("stays English when an old saved choice names another language", async () => {
    window.localStorage.setItem("i18nextLng", "zh-CN");
    vi.resetModules();
    const { default: i18n } = await import("../index");

    expect(i18n.language).toBe("en");
    expect(i18n.t("layout.settings")).toBe(en.layout.settings);
    window.localStorage.removeItem("i18nextLng");
  });
});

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
