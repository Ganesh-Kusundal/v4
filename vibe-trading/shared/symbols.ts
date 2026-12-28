/**
 * Canonical display-symbol & instrument normalization shared across frontend and backend.
 *
 * UI components display exchange/provider-agnostic symbols (`RELIANCE`, `NIFTY`,
 * `BANKNIFTY`, `SENSEX`, `INDIAVIX`) and never leak `.NS`, `.BO`, `^NSEI`, `YH:`,
 * `NSE:`, or internal broker security IDs.
 */

export const DISPLAY_INDEX_MAP: Record<string, string> = {
  "^NSEI": "NIFTY",
  "^NSEBANK": "BANKNIFTY",
  "^BSESN": "SENSEX",
  "^INDIAVIX": "INDIAVIX",
  "^CNXIT": "NIFTY IT",
  "^CNXAUTO": "NIFTY AUTO",
  "^CNXPHARMA": "NIFTY PHARMA",
  "^CNXFMCG": "NIFTY FMCG",
  "^CNXMETAL": "NIFTY METAL",
  "^CNXENERGY": "NIFTY ENERGY",
  "^CNXREALTY": "NIFTY REALTY",
  "INDIA VIX": "INDIAVIX",
  "NIFTY 50": "NIFTY",
  "NIFTY BANK": "BANKNIFTY",
};

const KNOWN_GLOBAL_SET = new Set([
  "AAPL", "MSFT", "NVDA", "GOOGL", "GOOG", "AMZN", "META", "TSLA", "SPY", "QQQ", "DIA", "IWM",
  "TLT", "GLD", "SLV", "XLK", "XLF", "XLV", "XLE", "XLY", "XLI", "XLP", "VOO", "VTI",
  "AMD", "AVGO", "NFLX", "JPM", "UNH", "XOM", "BRK-B", "ORCL", "CRM", "INTC",
  "^GSPC", "^IXIC", "^DJI", "^FTSE", "^N225", "^VIX", "GC=F", "CL=F", "BZ=F", "DX-Y.NYB",
]);

const INDIAN_INDEX_NAMES = new Set([
  "NIFTY", "NIFTY50", "NIFTY 50", "NSEI",
  "BANKNIFTY", "NIFTYBANK", "NIFTY BANK",
  "SENSEX", "BSESN", "BSE30",
  "INDIAVIX", "INDIA VIX",
  "NIFTY IT", "NIFTY AUTO", "NIFTY PHARMA", "NIFTY FMCG", "NIFTY METAL", "NIFTY ENERGY", "NIFTY REALTY",
  "NIFTY PSU BANK", "NIFTY HEALTHCARE", "NIFTY OIL AND GAS", "NIFTY CONSR DURBL", "NIFTY MEDIA", "NIFTYINFRA", "NIFTY IND DEFENCE",
  "FINNIFTY", "MIDCPNIFTY",
]);

/** Convert any internal/provider symbol (`RELIANCE.NS`, `NSE:TCS`, `IDX:NIFTY`, `^NSEI`) into a clean display ticker. */
export function toDisplaySymbol(raw: string): string {
  const s = raw.trim().toUpperCase();
  if (!s) return "";
  const withoutProvider = s.replace(/^(NSE:|BSE:|IDX:|YH:|NFO:|MCX:)/, "");
  if (DISPLAY_INDEX_MAP[withoutProvider]) return DISPLAY_INDEX_MAP[withoutProvider];
  if (withoutProvider.endsWith(".NS") || withoutProvider.endsWith(".BO")) {
    return withoutProvider.slice(0, -3);
  }
  return withoutProvider;
}

/** True when a clean or decorated symbol represents an Indian market instrument (INR). */
export function isIndianDisplaySymbol(raw: string | undefined | null): boolean {
  if (!raw) return false;
  const s = raw.trim().toUpperCase();
  if (!s) return false;
  if (s === "USDINR=X" || s.endsWith(".NS") || s.endsWith(".BO") || s.startsWith("NSE:") || s.startsWith("BSE:") || s.startsWith("IDX:") || s.startsWith("NFO:")) {
    return true;
  }
  if (DISPLAY_INDEX_MAP[s] || INDIAN_INDEX_NAMES.has(s)) return true;
  if (KNOWN_GLOBAL_SET.has(s) || s.startsWith("^") || s.includes("=") || s.includes("-") || s.includes("/")) {
    return false;
  }
  return /^[A-Z][A-Z0-9&]*$/.test(s);
}
