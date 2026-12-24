import { parseAddress, toSearch } from "../address";

const parse = (search: string) => parseAddress(new URLSearchParams(search));

it("reads the stock and interval", () => {
  expect(parse("?mode=trade&symbol=NSE:RELIANCE&tf=5m")).toEqual({ symbol: "NSE:RELIANCE", interval: "5m", rejected: null });
});

it("writes an address that reads back, including symbols with &", () => {
  expect(toSearch("NSE:M&M", "1d")).toBe("?mode=trade&symbol=NSE%3AM%26M&tf=1d");
  expect(parse(toSearch("NSE:M&M", "1d")).symbol).toBe("NSE:M&M");
});

it("upper-cases the stock", () => {
  expect(parse("?symbol=nse:bajaj-auto").symbol).toBe("NSE:BAJAJ-AUTO");
});

it("rejects anything but an NSE share, and unknown intervals", () => {
  expect(parse("?symbol=NFO:NIFTY26DECFUT")).toEqual({ symbol: null, interval: null, rejected: "NFO:NIFTY26DECFUT" });
  expect(parse("?tf=3m").interval).toBeNull();
  expect(parse("")).toEqual({ symbol: null, interval: null, rejected: null });
});
