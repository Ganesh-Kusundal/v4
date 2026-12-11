export interface PositionsPanel {
  dates: string[];
  symbols: string[];
  weightByDate: Map<string, Record<string, number>>;
}

export type AssetClass =
  | "a_share"
  | "us_equity"
  | "hk_equity"
  | "ca_equity"
  | "ar_equity"
  | "br_equity"
  | "uk_equity"
  | "taiwan_equity"
  | "vietnam_equity"
  | "europe_equity"
  | "kr_equity"
  | "jp_equity"
  | "india_equity"
  | "crypto"
  | "futures"
  | "forex"
  | "other";

export interface GroupWeight {
  group: string;
  weight: number;
}

export const CASH_SYMBOL = "__cash__";

const DATE_COLUMNS = new Set(["timestamp", "date", "time"]);

/**
 * True when a positions.csv column key is a date/time column rather than a
 * symbol weight column. Shared by the parser and the RunDetail `hasPositions`
 * gate so both treat timestamp/date/time identically.
 */
export function isDateColumn(key: string): boolean {
  return DATE_COLUMNS.has(key.toLowerCase());
}

const EQUITY_SUFFIX_MAP: Record<string, AssetClass> = {
  SH: "a_share",
  SZ: "a_share",
  BJ: "a_share",
  HK: "hk_equity",
  US: "us_equity",
  TO: "ca_equity",
  V: "ca_equity",
  BA: "ar_equity",
  SA: "br_equity",
  L: "uk_equity",
  TW: "taiwan_equity",
  TWO: "taiwan_equity",
  VN: "vietnam_equity",
  DE: "europe_equity",
  PA: "europe_equity",
  AS: "europe_equity",
  MI: "europe_equity",
  SW: "europe_equity",
  WA: "europe_equity",
  T: "jp_equity",
  KS: "kr_equity",
  KQ: "kr_equity",
  NS: "india_equity",
  BO: "india_equity",
};

const CRYPTO_QUOTE_SUFFIXES = new Set(["USDT", "USDC", "USD"]);

const FUTURES_EXCHANGE_SUFFIXES = new Set([
  "CFFEX", "SHFE", "DCE", "ZCE", "CZCE", "INE", "GFEX",
  "CBOT", "CME", "NYMEX", "COMEX", "ICE",
  "EUREX", "LME", "SGX", "TOCOM", "MCX",
]);

function parseWeightCell(raw: string | undefined): number {
  if (raw === undefined || raw === null || raw === "") return 0;
  const value = Number(raw);
  return Number.isFinite(value) ? value : 0;
}

export function parsePositionsPanel(rows: Array<Record<string, string>>): PositionsPanel {
  const dates: string[] = [];
  const symbols: string[] = [];
  const seenSymbols = new Set<string>();
  const weightByDate = new Map<string, Record<string, number>>();

  for (const row of rows) {
    let date = "";
    for (const [key, value] of Object.entries(row)) {
      if (isDateColumn(key)) {
        date = value ?? "";
        break;
      }
    }
    if (!date) continue;
    if (!weightByDate.has(date)) dates.push(date);
    const weights: Record<string, number> = weightByDate.get(date) ?? {};
    for (const [key, raw] of Object.entries(row)) {
      if (isDateColumn(key)) continue;
      if (!seenSymbols.has(key)) {
        seenSymbols.add(key);
        symbols.push(key);
      }
      weights[key] = parseWeightCell(raw);
    }
    weightByDate.set(date, weights);
  }

  return { dates, symbols, weightByDate };
}

/**
 * Heuristic asset-class classification mirroring the backend symbol rules.
 * Order matters: exchange suffixes first, then crypto quote pairs, then
 * forex shapes, then futures exchange suffixes, then bare alpha tickers.
 */
export function classifyAssetClass(symbol: string): AssetClass {
  const trimmed = symbol.trim();
  if (!trimmed) return "other";
  const upper = trimmed.toUpperCase();

  const dot = upper.lastIndexOf(".");
  if (dot >= 0) {
    const suffix = upper.slice(dot + 1);
    const equity = EQUITY_SUFFIX_MAP[suffix];
    if (equity) return equity;
    if (suffix === "FX") return "forex";
    if (FUTURES_EXCHANGE_SUFFIXES.has(suffix)) return "futures";
  }

  if (upper.endsWith("-PERP")) return "crypto";
  const hyphen = upper.lastIndexOf("-");
  if (hyphen >= 0 && CRYPTO_QUOTE_SUFFIXES.has(upper.slice(hyphen + 1))) return "crypto";
  if (/^(BTC|ETH|BNB|SOL|ADA|DOGE)\/USD$/.test(upper)) return "crypto";
  if (/^[A-Z]{3}\/[A-Z]{3}$/.test(upper)) return "forex";
  const slash = upper.lastIndexOf("/");
  if (slash >= 0 && CRYPTO_QUOTE_SUFFIXES.has(upper.slice(slash + 1))) return "crypto";

  if (/^[A-Z]{6}$/.test(upper)) return "forex";
  if (/^[A-Z]{1,5}$/.test(upper)) return "us_equity";

  return "other";
}

/**
 * Even-stride downsample that always keeps the first and last date.
 */
export function downsampleDates(dates: string[], maxPoints = 500): string[] {
  if (dates.length <= maxPoints || maxPoints < 2) return [...dates];
  const step = (dates.length - 1) / (maxPoints - 1);
  const picked: string[] = [];
  const seen = new Set<number>();
  for (let i = 0; i < maxPoints; i += 1) {
    const index = Math.round(i * step);
    if (!seen.has(index)) {
      seen.add(index);
      picked.push(dates[index]);
    }
  }
  if (picked[picked.length - 1] !== dates[dates.length - 1]) {
    picked.push(dates[dates.length - 1]);
  }
  return picked;
}
