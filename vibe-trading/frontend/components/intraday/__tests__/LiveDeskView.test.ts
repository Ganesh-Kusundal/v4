import { describe, expect, it } from "vitest";
import { matchesHeatmapSector, resolveSectorForItem } from "../LiveDeskView";
import { isIndianDisplaySymbol } from "../../../../shared/symbols.ts";

const tile = (sector: string, liquidPeers: string[] = []) =>
  ({ sector, liquidPeers, status: "Mixed" }) as unknown as Parameters<typeof matchesHeatmapSector>[2];

// Same order as the server's heatmap.
const SECTORS = [
  tile("Banking", ["SBIN", "HDFCBANK"]),
  tile("IT"),
  tile("Pharma", ["SUNPHARMA"]),
  tile("Auto"),
  tile("FMCG"),
  tile("Metals"),
  tile("Energy", ["RELIANCE"]),
  tile("Realty"),
  tile("Financial Services"),
  tile("PSU Banks", ["SBIN", "PNB"]),
  tile("Healthcare"),
  tile("Oil & Gas"),
  tile("Consumer Durables"),
  tile("Media"),
  tile("Infrastructure"),
  tile("Defence", ["HAL"]),
];

describe("sector of a screener row", () => {
  it.each([
    ["SBIN", "Financial Services", "Banking"],
    ["PNB", "Financial Services", "PSU Banks"],
    ["SUNPHARMA", "Healthcare", "Pharma"],
    ["RELIANCE", "Oil Gas & Consumable Fuels", "Energy"],
    ["HAL", "Capital Goods", "Defence"],
    ["HDFCLIFE", "Financial Services", "Financial Services"],
    ["FORTIS", "Healthcare", "Healthcare"],
    ["PETRONET", "Oil Gas & Consumable Fuels", "Oil & Gas"],
    ["CROMPTON", "Consumer Durables", "Consumer Durables"],
    ["DABUR", "Fast Moving Consumer Goods", "FMCG"],
    ["SAREGAMA", "Media Entertainment & Publication", "Media"],
    ["ACC", "Construction Materials", "Infrastructure"],
    ["INDUSTOWER", "Telecommunication", "Infrastructure"],
    ["TATAPOWER", "Power", "Energy"],
    ["COFORGE", "Information Technology", "IT"],
    ["UNOMINDA", "Automobile and Auto Components", "Auto"],
    ["INDHOTEL", "Consumer Services", null],
    ["SRF", "Chemicals", null],
  ])("%s (%s) is %s", (symbol, industry, sector) => {
    expect(resolveSectorForItem(symbol, industry, SECTORS)?.sector ?? null).toBe(sector);
  });

  it("keeps the filters NSE's industry names cannot split as broad as before", () => {
    expect(matchesHeatmapSector("FEDERALBNK", "Financial Services", SECTORS[0]!)).toBe(true);
    expect(matchesHeatmapSector("ALKEM", "Healthcare", SECTORS[2]!)).toBe(true);
  });
});

it("knows the new sector indices are Indian", () => {
  for (const name of ["NIFTY PSU BANK", "NIFTY HEALTHCARE", "NIFTY OIL AND GAS", "NIFTY CONSR DURBL", "NIFTY MEDIA", "NIFTYINFRA", "NIFTY IND DEFENCE"]) {
    expect(isIndianDisplaySymbol(name)).toBe(true);
  }
});
