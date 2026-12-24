import { instrumentDrawingsKey } from "openalgo-charts/draw";
import { createTier2Indicator } from "openalgo-charts/indicators";
import { createWidget, RAIL_GROUPS } from "openalgo-charts/widget";
import { expect, it } from "vitest";

import pkg from "../../../../package.json";

it("pins the exact library version", () => {
  expect(pkg.dependencies["openalgo-charts"]).toBe("2.7.5");
});
it("still has the names the workspace relies on", () => {
  expect(typeof createWidget).toBe("function");
  expect(typeof createTier2Indicator).toBe("function");
  expect(instrumentDrawingsKey({ symbol: "M&M", exchange: "NSE" })).toBe("NSE:M%26M");
  const tools = RAIL_GROUPS.flatMap((g) => g.items ?? []).map((i) => i.tool);
  expect(tools).toEqual(expect.arrayContaining(["anchored-vwap", "fixed-range-volume-profile"]));
});
