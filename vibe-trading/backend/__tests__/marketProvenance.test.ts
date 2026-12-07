/**
 * The dashboard's provenance rule: a row whose numbers came from the app's own
 * synthetic series or an unavailable source is never rendered as a live quote.
 */
import assert from "node:assert/strict";
import { test } from "node:test";

import {
  DATALAKE_SOURCE,
  isSyntheticMarketRow,
  liveText,
  provenanceLabel,
  SYNTHETIC_SOURCE,
  UNAVAILABLE_SOURCE,
  UNAVAILABLE_TEXT,
  UNKNOWN_TEXT,
} from "../../shared/format.ts";

test("synthetic and unavailable sources count as non-live, while datalake and gateway are real", () => {
  assert.equal(isSyntheticMarketRow({ source: "local_sim" }), true);
  assert.equal(isSyntheticMarketRow({ source: "unavailable" }), true);
  assert.equal(isSyntheticMarketRow({ source: "gateway" }), false, "a gateway row is real data");
  assert.equal(isSyntheticMarketRow({ source: "yahoo" }), false, "a proxied Yahoo row is real data");
  assert.equal(isSyntheticMarketRow({ source: "datalake" }), false, "a Core Parquet datalake row is real data");
  assert.equal(isSyntheticMarketRow({ source: "upstox" }), false, "a broker tag is real data");
  assert.equal(isSyntheticMarketRow({}), false, "an untagged row is not assumed fake");
  assert.equal(isSyntheticMarketRow(null), false, "a missing row blanks safely");
  assert.equal(isSyntheticMarketRow(undefined), false);
});

test("a synthetic or unavailable row's cell is the unknown mark, never a made-up number", () => {
  const synthetic = { source: SYNTHETIC_SOURCE };
  const unavailable = { source: UNAVAILABLE_SOURCE };
  const live = { source: "gateway" };
  const datalake = { source: DATALAKE_SOURCE };

  assert.equal(liveText(synthetic, "₹64.29"), UNKNOWN_TEXT);
  assert.equal(liveText(unavailable, "₹64.29"), UNKNOWN_TEXT);
  assert.equal(liveText(live, "₹84.95"), "₹84.95");
  assert.equal(liveText(datalake, "₹1,295.00"), "₹1,295.00");
  assert.equal(liveText(live, "-18.6%"), "-18.6%");
  assert.equal(liveText(undefined, "₹64.29"), "₹64.29");
  assert.equal(UNAVAILABLE_TEXT, "unavailable");
});

test("the provenance label names gateway, yahoo, datalake, unavailable, and simulated honestly", () => {
  assert.equal(provenanceLabel("gateway"), "Broker feed");
  assert.equal(provenanceLabel("yahoo"), "Yahoo Finance");
  assert.equal(provenanceLabel(DATALAKE_SOURCE), "Parquet Datalake");
  assert.equal(provenanceLabel(UNAVAILABLE_SOURCE), "Unavailable");
  assert.equal(provenanceLabel(SYNTHETIC_SOURCE), "Simulated");
  assert.equal(provenanceLabel("upstox"), "upstox", "an unfamiliar tag is passed through, not guessed");
});
