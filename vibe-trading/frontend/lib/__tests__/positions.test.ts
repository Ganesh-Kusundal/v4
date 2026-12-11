import {
  CASH_SYMBOL,
  classifyAssetClass,
  downsampleDates,
  parsePositionsPanel,
  type PositionsPanel,
} from "../positions";

describe("parsePositionsPanel", () => {
  it("parses string weights per date and collects symbols in first-seen order", () => {
    const panel = parsePositionsPanel([
      { timestamp: "2023-07-31", "159913.SZ": "0.0", "AAPL.US": "0.5" },
      { timestamp: "2023-08-01", "159913.SZ": "0.95", "BTC-USDT": "0.05" },
    ]);

    expect(panel.dates).toEqual(["2023-07-31", "2023-08-01"]);
    expect(panel.symbols).toEqual(["159913.SZ", "AAPL.US", "BTC-USDT"]);
    expect(panel.weightByDate.get("2023-07-31")).toEqual({ "159913.SZ": 0, "AAPL.US": 0.5 });
    expect(panel.weightByDate.get("2023-08-01")).toEqual({ "159913.SZ": 0.95, "BTC-USDT": 0.05 });
  });

  it("treats missing and NaN cells as 0", () => {
    const panel = parsePositionsPanel([
      { timestamp: "2024-01-02", "600519.SH": "not-a-number" },
      { timestamp: "2024-01-03" },
    ]);

    expect(panel.weightByDate.get("2024-01-02")).toEqual({ "600519.SH": 0 });
    expect(panel.weightByDate.get("2024-01-03")).toEqual({});
    expect(panel.symbols).toEqual(["600519.SH"]);
  });

  it("skips date columns case-insensitively and tolerates a date alias", () => {
    const panel = parsePositionsPanel([
      { Timestamp: "2024-02-01", "AAPL.US": "0.4" } as unknown as Record<string, string>,
      { date: "2024-02-02", "AAPL.US": "0.6" },
    ]);

    expect(panel.dates).toEqual(["2024-02-01", "2024-02-02"]);
    expect(panel.symbols).toEqual(["AAPL.US"]);
  });

  it("returns an empty panel for empty input", () => {
    const panel = parsePositionsPanel([]);
    expect(panel.dates).toEqual([]);
    expect(panel.symbols).toEqual([]);
    expect(panel.weightByDate.size).toBe(0);
  });
});

describe("classifyAssetClass parity with backend rules", () => {
  const cases: Array<[string, ReturnType<typeof classifyAssetClass>]> = [
    ["600519.SH", "a_share"],
    ["000001.SZ", "a_share"],
    ["830799.BJ", "a_share"],
    ["159913.SZ", "a_share"],
    ["00700.HK", "hk_equity"],
    ["AAPL.US", "us_equity"],
    ["BRK-B.US", "us_equity"],
    ["TD.TO", "ca_equity"],
    ["PNG.V", "ca_equity"],
    // Argentina (#1543) plus the two suffixes that landed on the backend
    // earlier and were never classified here, so they read as "other".
    ["GGAL.BA", "ar_equity"],
    ["GOOGL.BA", "ar_equity"],
    ["PETR4.SA", "br_equity"],
    ["HGLG11.SA", "br_equity"],
    ["VOD.L", "uk_equity"],
    ["VIC.VN", "vietnam_equity"],
    ["SAP.DE", "europe_equity"],
    ["MC.PA", "europe_equity"],
    ["ASML.AS", "europe_equity"],
    ["ENI.MI", "europe_equity"],
    ["NESN.SW", "europe_equity"],
    ["PKO.WA", "europe_equity"],
    ["005930.KS", "kr_equity"],
    ["035720.KQ", "kr_equity"],
    ["RELIANCE.NS", "india_equity"],
    ["TCS.BO", "india_equity"],
    ["BTC-USDT", "crypto"],
    ["ETH-USDC", "crypto"],
    ["SOL-USD", "crypto"],
    ["ETH/USDT", "crypto"],
    ["BTC-USDT-PERP", "crypto"],
    ["EURUSD", "forex"],
    ["EUR/USD", "forex"],
    ["XAU/USD", "forex"],
    ["BTC/USD", "crypto"],
    ["USDCNH", "forex"],
    ["XAUUSD.FX", "forex"],
    ["IF2406.CFFEX", "futures"],
    ["RB2510.SHFE", "futures"],
    ["M2509.DCE", "futures"],
    ["CL2512.NYMEX", "futures"],
    ["GC2512.COMEX", "futures"],
    ["AAPL", "us_equity"],
    ["NVDA", "us_equity"],
    ["", "other"],
    ["12345", "other"],
    ["BTCUSDT", "other"],
  ];

  it.each(cases)("classifies %s as %s", (symbol, expected) => {
    expect(classifyAssetClass(symbol)).toBe(expected);
  });

  it("covers at least 18 parity cases", () => {
    expect(cases.length).toBeGreaterThanOrEqual(18);
  });
});

describe("downsampleDates", () => {
  it("returns all dates when under the cap", () => {
    const dates = ["2024-01-01", "2024-01-02", "2024-01-03"];
    expect(downsampleDates(dates, 500)).toEqual(dates);
  });

  it("keeps first and last and stays within the cap", () => {
    const dates = Array.from({ length: 1234 }, (_, i) => `d${i}`);
    const result = downsampleDates(dates, 500);

    expect(result[0]).toBe("d0");
    expect(result[result.length - 1]).toBe("d1233");
    expect(result.length).toBeLessThanOrEqual(500);
    expect(new Set(result).size).toBe(result.length);
    for (let i = 1; i < result.length; i += 1) {
      expect(dates.indexOf(result[i])).toBeGreaterThan(dates.indexOf(result[i - 1]));
    }
  });

  it("returns a copy, not the original array", () => {
    const dates = ["a", "b"];
    const result = downsampleDates(dates);
    expect(result).toEqual(dates);
    expect(result).not.toBe(dates);
  });
});

// Taiwan exchange suffixes share one market, including letter-ending ETF codes.
describe("Taiwan asset classification", () => {
  it.each(["2330.TW", "6488.TWO", "00400A.TW", " 2330.tw ", "6488.two"])(
    "classifies %s as Taiwan equity", (symbol) => {
      expect(classifyAssetClass(symbol)).toBe("taiwan_equity");
    },
  );
  it.each(["2330.TWX", "6488.TWOX", "2330"])("does not overmatch %s", (symbol) => {
    expect(classifyAssetClass(symbol)).toBe("other");
  });
});
