import assert from "node:assert/strict";
import { test } from "node:test";

import {
  GATEWAY_INDEX_IDS,
  gatewayIndexId,
  gatewaySourceLabel,
  gatewaySymbol,
  gatewayYahooSymbol,
  INDIAN_INDEX_ALIASES,
  yahooSymbol,
} from "../services/gateway.ts";

test("the index table maps every Yahoo symbol the app uses to its gateway id", () => {
  const expected: Record<string, string> = {
    "^NSEI": "IDX:NIFTY",
    "^NSEBANK": "IDX:BANKNIFTY",
    "^BSESN": "IDX:SENSEX",
    "^INDIAVIX": "IDX:INDIA VIX",
    "^CNXIT": "IDX:NIFTY IT",
    "^CNXPHARMA": "IDX:NIFTY PHARMA",
    "^CNXAUTO": "IDX:NIFTY AUTO",
    "^CNXFMCG": "IDX:NIFTY FMCG",
    "^CNXMETAL": "IDX:NIFTY METAL",
    "^CNXENERGY": "IDX:NIFTY ENERGY",
    "^CNXREALTY": "IDX:NIFTY REALTY",
  };
  assert.deepEqual(Object.keys(GATEWAY_INDEX_IDS).sort(), Object.keys(expected).sort());
  for (const [symbol, id] of Object.entries(expected)) {
    assert.equal(GATEWAY_INDEX_IDS[symbol], id, symbol);
    assert.equal(gatewayIndexId(symbol), id, symbol);
  }
  assert.equal(Object.keys(expected).length, 11);
});

test("an index alias resolves to the same id as its Yahoo symbol", () => {
  for (const [alias, symbol] of Object.entries(INDIAN_INDEX_ALIASES)) {
    assert.equal(gatewayIndexId(alias), GATEWAY_INDEX_IDS[symbol], alias);
  }
  assert.equal(gatewayIndexId("nifty"), "IDX:NIFTY");
  assert.equal(gatewayIndexId("NIFTY IT"), "IDX:NIFTY IT");
  assert.equal(gatewayIndexId("IDX:SENSEX"), "IDX:SENSEX", "an id passes through");
  assert.equal(gatewaySymbol("NSE:FLUOROCHEM.NS"), "NSE:FLUOROCHEM");
  assert.equal(gatewaySymbol("BSE:RELIANCE.BO"), "BSE:RELIANCE");
});

test("anything that is not an index goes out as a YH: id", () => {
  assert.equal(gatewayYahooSymbol("^GSPC"), "YH:^GSPC");
  assert.equal(gatewayYahooSymbol("CL=F"), "YH:CL=F");
  assert.equal(gatewayYahooSymbol("DX-Y.NYB"), "YH:DX-Y.NYB");
  assert.equal(gatewayYahooSymbol("BTC/USDT"), "YH:BTC-USD");
  assert.equal(gatewayYahooSymbol("600519.SH"), "YH:600519.SS");
  assert.equal(gatewayYahooSymbol("RELIANCE"), "YH:RELIANCE.NS");
  assert.equal(gatewayYahooSymbol("YH:AAPL"), "YH:AAPL", "an id passes through");
  assert.equal(gatewayYahooSymbol("  "), null);
});

test("an index has no broker id and a broker id is not rewritten", () => {
  assert.equal(gatewaySymbol("^NSEI"), null);
  assert.equal(gatewaySymbol("RELIANCE.NS"), "NSE:RELIANCE");
  assert.equal(gatewaySymbol("TCS"), "NSE:TCS");
  assert.equal(gatewaySymbol("HDFCBANK.BO"), "BSE:HDFCBANK");
  assert.equal(gatewaySymbol("NFO:261225P24000"), "NFO:261225P24000");
  assert.equal(gatewaySymbol("^GSPC"), null);
  assert.equal(gatewaySymbol("BTC-USD"), null);
  // gatewaySymbol is unchanged by the index/proxy layer: an index never becomes
  // a broker probe.
  assert.equal(gatewayIndexId("RELIANCE.NS"), null);
});

test("the source label follows the id, not the endpoint", () => {
  assert.equal(gatewaySourceLabel("NSE:RELIANCE"), "gateway");
  assert.equal(gatewaySourceLabel("IDX:NIFTY"), "gateway");
  assert.equal(gatewaySourceLabel("IDX:NIFTY IT"), "gateway");
  assert.equal(gatewaySourceLabel("YH:^GSPC"), "yahoo");
});

test("the Yahoo normaliser still resolves aliases before suffixing", () => {
  assert.equal(yahooSymbol("NIFTY"), "^NSEI");
  assert.equal(yahooSymbol("SBIN"), "SBIN.NS");
  assert.equal(yahooSymbol("AAPL"), "AAPL");
});
