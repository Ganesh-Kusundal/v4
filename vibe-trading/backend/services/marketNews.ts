import {
  gatewayFailureMessage,
  gatewayNews,
  gatewayYahooSymbol,
  type GatewayCallOutcome,
  type GatewayNewsItem,
} from "./gateway.ts";
import { toDisplaySymbol } from "../../shared/symbols.ts";

export type SentimentLabel = "bullish" | "neutral" | "bearish";export type AggregateSentimentLabel =
  | "Bullish"
  | "Constructive"
  | "Neutral"
  | "Cautious"
  | "Bearish";
export type NewsTopic = "all" | "equities" | "macro" | "crypto" | "commodities";

export interface MarketNewsItem {
  id: string;
  title: string;
  publisher: string;
  url: string;
  /** ISO-8601, or null when the provider did not supply a usable publish time. */
  published_at: string | null;
  related_tickers: string[];
  sentiment: SentimentLabel;
  sentiment_score: number;
  topic: Exclude<NewsTopic, "all">;
}

export interface MarketSentimentResponse {
  as_of: string;
  provider: string;
  topic: NewsTopic;
  filter_symbol: string | null;
  summary: {
    score: number;
    label: AggregateSentimentLabel;
    bullish_count: number;
    neutral_count: number;
    bearish_count: number;
    total_count: number;
    bullish_pct: number;
    neutral_pct: number;
    bearish_pct: number;
  };
  headlines: MarketNewsItem[];
  /**
   * Set when the feed is empty *because the source refused*: which source failed,
   * in the reader's terms. A `YH:` request is served by Yahoo and nothing else, so
   * it is never a broker outage — see `gatewayFailureMessage`. Absent when the
   * feed answered.
   */
  note?: string;
}

const VALID_TOPICS = new Set<NewsTopic>(["all", "equities", "macro", "crypto", "commodities"]);
const SAFE_SYMBOL_RE = /^[A-Z0-9.\-^=]{1,12}$/;

const TOPIC_SYMBOLS: Record<NewsTopic, string[]> = {
  all: ["^NSEI", "^NSEBANK", "RELIANCE.NS", "HDFCBANK.NS", "TCS.NS", "USDINR=X"],
  equities: ["^NSEI", "^NSEBANK", "RELIANCE.NS", "TCS.NS", "HDFCBANK.NS", "ICICIBANK.NS"],
  macro: ["^NSEI", "USDINR=X", "^INDIAVIX", "BZ=F"],
  crypto: ["BTC-USD", "ETH-USD", "SOL-USD"],
  commodities: ["GOLDBEES.NS", "BZ=F", "CL=F", "TATASTEEL.NS"],
};

const BULLISH_TERMS = [
  "surge",
  "surges",
  "surging",
  "rally",
  "rallies",
  "rallying",
  "gain",
  "gains",
  "jump",
  "jumps",
  "soar",
  "soars",
  "record high",
  "all-time high",
  "beat",
  "beats",
  "tops",
  "outperform",
  "upgrade",
  "upgrades",
  "bullish",
  "rebound",
  "rebounds",
  "growth",
  "strong",
  "higher",
  "boost",
  "boosts",
  "breakout",
  "optimism",
  "boom",
  "expands",
  "expansion",
  "buy",
  "upside",
  "recovery",
  "climbs",
  "rises",
  "rising",
  "momentum",
  "profit",
  "profits",
];

const BEARISH_TERMS = [
  "plunge",
  "plunges",
  "drop",
  "drops",
  "fall",
  "falls",
  "falling",
  "slump",
  "slumps",
  "selloff",
  "sell-off",
  "crash",
  "tumble",
  "tumbles",
  "sink",
  "sinks",
  "slide",
  "slides",
  "decline",
  "declines",
  "miss",
  "misses",
  "downgrade",
  "downgrades",
  "bearish",
  "warning",
  "warns",
  "recession",
  "fear",
  "fears",
  "risk",
  "risks",
  "weak",
  "weakness",
  "loss",
  "losses",
  "lower",
  "pressure",
  "layoff",
  "layoffs",
  "tariff",
  "tariffs",
  "inflation",
  "volatility",
  "debt",
  "default",
  "headwind",
  "headwinds",
  "downside",
  "cut",
  "cuts",
  "retreat",
];

const CACHE_TTL_MS = 3 * 60 * 1000;
const EMPTY_CACHE_TTL_MS = 15 * 1000;
const newsCache = new Map<string, { data: MarketSentimentResponse; fetchedAt: number }>();

const SYMBOL_NEWS_KEYWORDS: Record<string, string[]> = {
  RELIANCE: ["reliance", "jio"],
  TCS: ["tcs", "tata consultancy"],
  HDFCBANK: ["hdfc bank", "hdfc"],
  INFY: ["infosys", "infy"],
  ICICIBANK: ["icici bank", "icici"],
  SBIN: ["sbi", "state bank"],
  NIFTY: ["nifty", "nse"],
  BANKNIFTY: ["bank nifty", "banking"],
  SENSEX: ["sensex", "bse"],
  BTC: ["bitcoin", "btc"],
  ETH: ["ethereum", "eth"],
};

function matchesSymbolNews(title: string, rawSymbol: string): boolean {
  const clean = toDisplaySymbol(rawSymbol).replace(/[^A-Z0-9]/g, "");
  if (!clean) return false;
  const lower = title.toLowerCase();
  const extra = SYMBOL_NEWS_KEYWORDS[clean] ?? [];
  const terms = [clean.toLowerCase(), ...extra];
  return terms.some((term) => term.length >= 3 && lower.includes(term));
}

function sanitizeHttpUrl(raw: unknown): string | null {
  if (typeof raw !== "string" || !raw.trim()) return null;
  try {
    const parsed = new URL(raw.trim());
    if (parsed.protocol !== "https:" && parsed.protocol !== "http:") return null;
    return parsed.toString();
  } catch {
    return null;
  }
}

function scoreHeadline(title: string): { sentiment: SentimentLabel; score: number } {
  const lower = title.toLowerCase();
  let pos = 0;
  let neg = 0;

  for (const term of BULLISH_TERMS) {
    if (lower.includes(term)) pos += 1;
  }
  for (const term of BEARISH_TERMS) {
    if (lower.includes(term)) neg += 1;
  }

  const net = pos - neg;
  if (net === 0) return { sentiment: "neutral", score: 0 };
  const clamped = Math.max(-1, Math.min(1, net / Math.max(2, pos + neg)));
  const score = Number(clamped.toFixed(2));
  if (score >= 0.15) return { sentiment: "bullish", score };
  if (score <= -0.15) return { sentiment: "bearish", score };
  return { sentiment: "neutral", score };
}

function classifyTopic(title: string, tickers: string[]): Exclude<NewsTopic, "all"> {
  const lower = title.toLowerCase();
  const upperTickers = tickers.map((t) => t.toUpperCase());

  if (
    upperTickers.some((t) => t.includes("BTC") || t.includes("ETH") || t.includes("SOL")) ||
    /\b(bitcoin|crypto|ethereum|btc|blockchain|stablecoin|digital asset)\b/.test(lower)
  ) {
    return "crypto";
  }
  if (
    upperTickers.some((t) => ["GLD", "SLV", "XLE", "USO", "GOLDBEES.NS", "BZ=F", "CL=F"].includes(t)) ||
    /\b(gold|silver|oil|crude|brent|opec|commodit|copper|bullion|energy|mcx)\b/.test(lower)
  ) {
    return "commodities";
  }
  if (
    upperTickers.some((t) => ["TLT", "IEF", "SHY", "DXY", "USDINR=X", "^INDIAVIX"].includes(t)) ||
    /\b(rbi|reserve bank|repo rate|sebi|rupee|inr|fii|dii|gst|monsoon|fed|federal reserve|treasury|yield|bond|inflation|cpi|wpi|gdp|payroll|rates|central bank|tariff|macro)\b/.test(
      lower,
    )
  ) {
    return "macro";
  }
  return "equities";
}

/** A publish stamp further ahead than this is not a publish time. */
const FUTURE_STAMP_TOLERANCE_MS = 24 * 60 * 60 * 1000;

/**
 * Turns a provider stamp into ISO, or `null` when the provider did not say.
 * Returning "now" for an unknown stamp is a fabricated fact: a newest-first
 * feed then pins that headline to the top and labels it "just now". A stamp
 * beyond tomorrow is equally not a publish time, so it becomes `null` too
 * rather than being clamped into range.
 */
function normalizeIsoTimestamp(epochSecondsOrIso: unknown): string | null {
  let ms = Number.NaN;
  if (typeof epochSecondsOrIso === "number" && Number.isFinite(epochSecondsOrIso)) {
    ms = epochSecondsOrIso > 1e12 ? epochSecondsOrIso : epochSecondsOrIso * 1000;
  } else if (typeof epochSecondsOrIso === "string" && epochSecondsOrIso.trim()) {
    ms = Date.parse(epochSecondsOrIso);
  }
  if (!Number.isFinite(ms)) return null;
  if (ms > Date.now() + FUTURE_STAMP_TOLERANCE_MS) return null;
  return new Date(ms).toISOString();
}

/** Sort weight for a publish stamp; unknown (null or unparseable) is the oldest. */
function publishedMs(item: MarketNewsItem): number {
  const ms = item.published_at === null ? Number.NaN : Date.parse(item.published_at);
  return Number.isFinite(ms) ? ms : Number.NEGATIVE_INFINITY;
}

/** Newest-first, undated rows last. The one comparator every news feed sorts with. */
function byPublishedDesc(a: MarketNewsItem, b: MarketNewsItem): number {
  const left = publishedMs(a);
  const right = publishedMs(b);
  // Two unknowns compare equal rather than through `-Infinity - -Infinity`,
  // which is NaN and would leave the order arbitrary.
  return left === right ? 0 : right - left;
}

function sanitizeTickers(raw: unknown, fallbackSymbol?: string): string[] {
  const set = new Set<string>();
  if (Array.isArray(raw)) {
    for (const item of raw) {
      if (typeof item === "string") {
        const clean = item.trim().toUpperCase();
        if (SAFE_SYMBOL_RE.test(clean)) set.add(clean);
      }
    }
  }
  if (fallbackSymbol && SAFE_SYMBOL_RE.test(fallbackSymbol) && set.size === 0) {
    set.add(fallbackSymbol);
  }
  return Array.from(set).slice(0, 4);
}

async function fetchFinnhubNews(apiKey: string, filterSymbol: string | null): Promise<MarketNewsItem[]> {
  try {
    const today = new Date().toISOString().slice(0, 10);
    const weekAgo = new Date(Date.now() - 7 * 86400 * 1000).toISOString().slice(0, 10);
    const isSingleEquity = Boolean(filterSymbol && /^[A-Z]{1,6}$/.test(filterSymbol));
    const url = isSingleEquity
      ? `https://finnhub.io/api/v1/company-news?symbol=${encodeURIComponent(filterSymbol!)}&from=${weekAgo}&to=${today}`
      : "https://finnhub.io/api/v1/news?category=general";

    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 4500);
    const res = await fetch(url, {
      signal: controller.signal,
      headers: {
        "X-Finnhub-Token": apiKey,
        Accept: "application/json",
      },
    });
    clearTimeout(timer);
    if (!res.ok) return [];

    const rows = (await res.json()) as Array<{
      id?: number;
      headline?: string;
      source?: string;
      url?: string;
      datetime?: number;
      related?: string;
    }>;
    if (!Array.isArray(rows)) return [];

    const items: MarketNewsItem[] = [];
    for (const row of rows.slice(0, 20)) {
      const title = typeof row.headline === "string" ? row.headline.trim() : "";
      const safeUrl = sanitizeHttpUrl(row.url);
      if (!title || !safeUrl) continue;
      const relatedList =
        typeof row.related === "string" && row.related.trim()
          ? row.related.split(",").map((s) => s.trim())
          : [];
      const tickers = sanitizeTickers(relatedList, filterSymbol ?? undefined);
      const { sentiment, score } = scoreHeadline(title);
      items.push({
        id: String(row.id ?? `${items.length}_${title.slice(0, 20)}`),
        title,
        publisher: typeof row.source === "string" && row.source.trim() ? row.source.trim() : "Finnhub",
        url: safeUrl,
        published_at: normalizeIsoTimestamp(row.datetime),
        related_tickers: tickers,
        sentiment,
        sentiment_score: score,
        topic: classifyTopic(title, tickers),
      });
    }
    return items;
  } catch {
    return [];
  }
}

async function fetchNewsApiHeadlines(apiKey: string, filterSymbol: string | null): Promise<MarketNewsItem[]> {
  try {
    const url = filterSymbol
      ? `https://newsapi.org/v2/everything?q=${encodeURIComponent(filterSymbol)}&language=en&sortBy=publishedAt&pageSize=18`
      : "https://newsapi.org/v2/top-headlines?country=in&category=business&pageSize=18";
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 4500);
    const res = await fetch(url, {
      signal: controller.signal,
      headers: {
        "X-Api-Key": apiKey,
        Accept: "application/json",
      },
    });
    clearTimeout(timer);
    if (!res.ok) return [];

    const json = (await res.json()) as {
      articles?: Array<{
        title?: string;
        url?: string;
        publishedAt?: string;
        source?: { name?: string };
      }>;
    };
    const articles = Array.isArray(json.articles) ? json.articles : [];
    const items: MarketNewsItem[] = [];
    for (const art of articles) {
      const title = typeof art.title === "string" ? art.title.trim() : "";
      const safeUrl = sanitizeHttpUrl(art.url);
      if (!title || title === "[Removed]" || !safeUrl) continue;
      const tickers = sanitizeTickers([], filterSymbol ?? undefined);
      const { sentiment, score } = scoreHeadline(title);
      items.push({
        id: `newsapi_${items.length}_${title.slice(0, 20)}`,
        title,
        publisher: art.source?.name?.trim() || "NewsAPI",
        url: safeUrl,
        published_at: normalizeIsoTimestamp(art.publishedAt),
        related_tickers: tickers,
        sentiment,
        sentiment_score: score,
        topic: classifyTopic(title, tickers),
      });
    }
    return items;
  } catch {
    return [];
  }
}

function summarizeSentiment(items: MarketNewsItem[]): MarketSentimentResponse["summary"] {
  const total = items.length;
  let bullish = 0;
  let neutral = 0;
  let bearish = 0;
  let scoreSum = 0;

  for (const item of items) {
    if (item.sentiment === "bullish") bullish += 1;
    else if (item.sentiment === "bearish") bearish += 1;
    else neutral += 1;
    scoreSum += item.sentiment_score;
  }

  const avgScore = total > 0 ? Math.round((scoreSum / total) * 100) : 0;
  let label: AggregateSentimentLabel = "Neutral";
  if (avgScore >= 25) label = "Bullish";
  else if (avgScore >= 8) label = "Constructive";
  else if (avgScore <= -25) label = "Bearish";
  else if (avgScore <= -8) label = "Cautious";

  const bullishPct = total > 0 ? Math.round((bullish / total) * 100) : 0;
  const bearishPct = total > 0 ? Math.round((bearish / total) * 100) : 0;
  const neutralPct = total > 0 ? Math.max(0, 100 - bullishPct - bearishPct) : 0;

  return {
    score: avgScore,
    label,
    bullish_count: bullish,
    neutral_count: neutral,
    bearish_count: bearish,
    total_count: total,
    bullish_pct: bullishPct,
    neutral_pct: neutralPct,
    bearish_pct: bearishPct,
  };
}

/**
 * The one gateway-news mapper. A broker's own news desk (`NSE:` ids) and the
 * proxied Yahoo feed (`YH:` ids) arrive in the same payload shape, so both
 * providers of symbol news go through here: heading becomes the title,
 * article_link the url, and the instrument ids' bare tokens (NSE:TCS → TCS,
 * YH:RELIANCE.NS → RELIANCE.NS) become the ticker chips the UI renders.
 */
function mapGatewayNewsItems(payload: {
  items: GatewayNewsItem[];
  broker?: string;
}): MarketNewsItem[] {
  // Intentional: the row's own `publisher` is not used. A gateway feed is answered by
  // one runtime for the whole request, so the request-level `broker` is the provider
  // label the UI's provider filter expects; a Yahoo row's publisher is a outlet name
  // ("Example News") and would fragment that filter per article.
  const publisher = payload.broker ? payload.broker.charAt(0).toUpperCase() + payload.broker.slice(1) : "Broker";
  const items: MarketNewsItem[] = [];
  for (const row of payload.items) {
    // `gatewayNews` only checks the array; a row inside it can be anything the
    // upstream feed serialized. A malformed row is dropped, never fatal.
    if (!row || typeof row !== "object" || Array.isArray(row)) continue;
    const title = typeof row.heading === "string" ? row.heading.trim() : "";
    const safeUrl = sanitizeHttpUrl(row.article_link);
    if (!title || !safeUrl) continue;
    // Instrument ids carry their family prefix; the chip UI wants the bare token,
    // and sanitizeTickers is the same filter every other feed goes through.
    const tickers = sanitizeTickers(
      (Array.isArray(row.instruments) ? row.instruments : []).map(
        (iid) => (typeof iid === "string" ? (iid.split(":").pop() ?? "") : ""),
      ),
    );
    const { sentiment, score } = scoreHeadline(title);
    items.push({
      id: `gw_${items.length}_${title.slice(0, 24)}`,
      title,
      publisher,
      url: safeUrl,
      published_at: normalizeIsoTimestamp(row.published_time),
      related_tickers: tickers,
      sentiment,
      sentiment_score: score,
      topic: classifyTopic(title, tickers),
    });
  }
  return items;
}

/** The `YH:` id family for a set of Yahoo symbols — one request, one family. */
function yahooNewsIds(symbols: string[]): string[] {
  return symbols.map(gatewayYahooSymbol).filter((id): id is string => id !== null);
}

/**
 * Symbol news from the gateway. `ids` must carry one instrument-id family —
 * broker ids for a broker feed, `YH:` ids for the proxied Yahoo feed — because
 * the gateway rejects a request that mixes them.
 */
async function fetchGatewayNews(
  ids: string[],
  pageSize: number,
  outcome?: GatewayCallOutcome,
): Promise<MarketNewsItem[]> {
  try {
    const payload = await gatewayNews(ids, pageSize, outcome);
    if (!payload || payload.items.length === 0) return [];
    return mapGatewayNewsItems(payload);
  } catch {
    // Gateway news is additive everywhere it is awaited (the global-news
    // Promise.all included): one malformed upstream body must not 500 the route
    // or discard the RSS results collected beside it.
    return [];
  }
}

export async function getMarketSentiment(options: {
  symbol?: string | null;
  topic?: string | null;
  forceRefresh?: boolean;
}): Promise<MarketSentimentResponse> {
  const rawTopic = (options.topic ?? "all").trim().toLowerCase() as NewsTopic;
  const topic: NewsTopic = VALID_TOPICS.has(rawTopic) ? rawTopic : "all";

  const rawSymbol = (options.symbol ?? "").trim().toUpperCase();
  const filterSymbol = rawSymbol && SAFE_SYMBOL_RE.test(rawSymbol) ? rawSymbol : null;

  const cacheKey = `${topic}:${filterSymbol ?? "*"}`;
  const cached = newsCache.get(cacheKey);
  const ttl = cached && cached.data.headlines.length > 0 ? CACHE_TTL_MS : EMPTY_CACHE_TTL_MS;
  if (!options.forceRefresh && cached && Date.now() - cached.fetchedAt < ttl) {
    return cached.data;
  }

  let provider = "Yahoo Finance";
  let collected: MarketNewsItem[] = [];
  let note: string | undefined;

  const finnhubKey = process.env.FINNHUB_API_KEY?.trim();
  const newsApiKey = process.env.NEWS_API_KEY?.trim();

  // Gateway-first for a single symbol: the broker's own news desk outranks
  // Finnhub/NewsAPI/Yahoo. An empty or failed gateway answer leaves the chain
  // below exactly as it was — no new UI states, just a different provider tag.
  if (filterSymbol) {
    collected = await fetchGatewayNews([filterSymbol], 16);
    if (collected.length > 0) provider = `Gateway (${collected[0].publisher})`;
  }

  if (collected.length === 0 && finnhubKey && finnhubKey !== "MY_FINNHUB_API_KEY") {
    collected = await fetchFinnhubNews(finnhubKey, filterSymbol);
    if (collected.length > 0) provider = "Finnhub";
  }

  if (collected.length === 0 && newsApiKey && newsApiKey !== "MY_NEWS_API_KEY") {
    collected = await fetchNewsApiHeadlines(newsApiKey, filterSymbol);
    if (collected.length > 0) provider = "NewsAPI";
  }

  if (collected.length === 0) {
    provider = "Yahoo (via gateway)";
    // Try gateway `YH:` feed first; if Yahoo refuses (e.g. 429 rate-limit),
    // fall back to live multi-outlet RSS headlines so Market Sentiment stays live.
    const symbolsToQuery = filterSymbol ? [filterSymbol] : TOPIC_SYMBOLS[topic];
    const ids = yahooNewsIds(symbolsToQuery);
    const yahooOutcome: GatewayCallOutcome = { reached: false };
    collected = await fetchGatewayNews(ids, filterSymbol ? 14 : 6, yahooOutcome);

    if (collected.length === 0) {
      const rssResults = await Promise.allSettled(
        GLOBAL_NEWS_FEEDS.map((feed) => fetchRssOutletNews(feed)),
      );
      const rssItems: MarketNewsItem[] = [];
      for (const res of rssResults) {
        if (res.status !== "fulfilled") continue;
        for (const item of res.value) {
          if (filterSymbol && !matchesSymbolNews(item.title, filterSymbol)) continue;
          rssItems.push({
            id: item.id,
            title: item.title,
            publisher: item.publisher,
            url: item.url,
            published_at: item.published_at,
            related_tickers: item.related_tickers,
            sentiment: item.sentiment,
            sentiment_score: item.sentiment_score,
            topic: item.topic,
          });
        }
      }
      if (rssItems.length > 0) {
        collected = rssItems;
        const pubs = Array.from(new Set(rssItems.map((i) => i.publisher))).slice(0, 3);
        provider = `RSS (${pubs.join(", ")})`;
      } else if (ids.length) {
        note = gatewayFailureMessage(ids[0], yahooOutcome);
      }
    }
  }

  // Deduplicate by normalized title and URL, sort newest-first
  const seen = new Set<string>();
  const deduped: MarketNewsItem[] = [];
  for (const item of collected) {
    const key = item.title.toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
    if (!key || seen.has(key)) continue;
    seen.add(key);
    deduped.push(item);
  }

  deduped.sort(byPublishedDesc);

  // If topic filter is active (and not single-symbol), prefer topic-matching articles first
  const filtered =
    !filterSymbol && topic !== "all"
      ? [
          ...deduped.filter((item) => item.topic === topic),
          ...deduped.filter((item) => item.topic !== topic),
        ].slice(0, 16)
      : deduped.slice(0, 16);

  const response: MarketSentimentResponse = {
    as_of: new Date().toISOString(),
    provider,
    topic,
    filter_symbol: filterSymbol,
    summary: summarizeSentiment(filtered),
    headlines: filtered,
    // Only present when the source refused: an empty feed the reader has to
    // explain themselves is how a Yahoo block ended up blamed on the brokers.
    ...(note ? { note } : {}),
  };

  newsCache.set(cacheKey, { data: response, fetchedAt: Date.now() });
  return response;
}

export type NewsRegion = "all" | "india" | "global";

export interface GlobalMarketNewsItem extends MarketNewsItem {
  region: "india" | "global";
}

export interface GlobalMarketNewsResponse {
  as_of: string;
  region: NewsRegion;
  topic: NewsTopic;
  providers: string[];
  summary: MarketSentimentResponse["summary"];
  india_count: number;
  global_count: number;
  headlines: GlobalMarketNewsItem[];
}

const GLOBAL_NEWS_FEEDS: Array<{
  url: string;
  publisher: string;
  region: "india" | "global";
  defaultTopic?: Exclude<NewsTopic, "all">;
}> = [
  {
    url: "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms",
    publisher: "Economic Times",
    region: "india",
    defaultTopic: "equities",
  },
  {
    url: "https://www.livemint.com/rss/markets",
    publisher: "Mint",
    region: "india",
    defaultTopic: "equities",
  },
  {
    url: "https://www.moneycontrol.com/rss/marketreports.xml",
    publisher: "Moneycontrol",
    region: "india",
    defaultTopic: "equities",
  },
  {
    url: "https://www.business-standard.com/rss/markets-106.rss",
    publisher: "Business Standard",
    region: "india",
    defaultTopic: "equities",
  },
  {
    url: "https://www.cnbc.com/id/100003114/device/rss/rss.html",
    publisher: "CNBC",
    region: "global",
    defaultTopic: "macro",
  },
  {
    url: "https://feeds.content.dowjones.io/public/rss/mw_topstories",
    publisher: "MarketWatch",
    region: "global",
    defaultTopic: "equities",
  },
  {
    url: "https://feeds.bbci.co.uk/news/business/rss.xml",
    publisher: "BBC Business",
    region: "global",
    defaultTopic: "macro",
  },
];

const globalNewsCache = new Map<string, { data: GlobalMarketNewsResponse; fetchedAt: number }>();

/**
 * The Yahoo symbols the news screen stands each region on, as gateway `YH:` ids,
 * and the page size one request asks for. The id lists stay region-separated:
 * one request carries one instrument-id family, and the gateway rejects a
 * request that mixes `YH:` ids with broker ids.
 */
const SYMBOL_NEWS_IDS: Record<"india" | "global", string[]> = {
  india: yahooNewsIds(["^NSEI", "RELIANCE.NS", "HDFCBANK.NS"]),
  global: yahooNewsIds(["^GSPC", "CL=F", "DX-Y.NYB"]),
};
const SYMBOL_NEWS_PAGE_SIZE = 5;

function decodeXmlEntities(raw: string): string {
  return raw
    .replace(/<!\[CDATA\[([\s\S]*?)\]\]>/g, "$1")
    .replace(/&amp;/g, "&")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&quot;/g, "\"")
    .replace(/&#39;|&apos;/g, "'")
    .replace(/&#x([0-9a-fA-F]+);/g, (_m, hex) => String.fromCharCode(parseInt(hex, 16)))
    .replace(/&#(\d+);/g, (_m, dec) => String.fromCharCode(parseInt(dec, 10)))
    .replace(/<[^>]+>/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

function extractXmlTag(block: string, tag: string): string {
  const re = new RegExp(`<${tag}(?:\\s+[^>]*)?>([\\s\\S]*?)<\\/${tag}>`, "i");
  const m = re.exec(block);
  return m ? decodeXmlEntities(m[1]) : "";
}

async function fetchRssOutletNews(feed: {
  url: string;
  publisher: string;
  region: "india" | "global";
}): Promise<GlobalMarketNewsItem[]> {
  try {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 3800);
    const res = await fetch(feed.url, {
      signal: controller.signal,
      headers: {
        "User-Agent": "Mozilla/5.0 (compatible; MarketPulseBot/1.0)",
        Accept: "application/rss+xml, application/xml, text/xml, */*",
      },
    });
    clearTimeout(timer);
    if (!res.ok) return [];
    const xml = await res.text();
    const items: GlobalMarketNewsItem[] = [];
    const itemRegex = /<item\b[^>]*>([\s\S]*?)<\/item>/gi;
    let match: RegExpExecArray | null;
    while ((match = itemRegex.exec(xml)) !== null && items.length < 10) {
      const block = match[1];
      const title = extractXmlTag(block, "title");
      const rawLink = extractXmlTag(block, "link");
      const safeUrl = sanitizeHttpUrl(rawLink);
      if (!title || !safeUrl) continue;
      const pubDate = extractXmlTag(block, "pubDate") || extractXmlTag(block, "dc:date");
      const { sentiment, score } = scoreHeadline(title);
      items.push({
        id: `${feed.publisher.toLowerCase().replace(/\s+/g, "_")}_${items.length}_${title.slice(0, 18)}`,
        title,
        publisher: feed.publisher,
        url: safeUrl,
        published_at: normalizeIsoTimestamp(pubDate),
        related_tickers: [],
        sentiment,
        sentiment_score: score,
        topic: classifyTopic(title, []),
        region: feed.region,
      });
    }
    return items;
  } catch {
    return [];
  }
}

export async function getGlobalMarketNews(options: {
  region?: string | null;
  topic?: string | null;
  forceRefresh?: boolean;
}): Promise<GlobalMarketNewsResponse> {
  const rawRegion = (options.region ?? "all").trim().toLowerCase();
  const region: NewsRegion =
    rawRegion === "india" || rawRegion === "global" ? rawRegion : "all";
  const rawTopic = (options.topic ?? "all").trim().toLowerCase() as NewsTopic;
  const topic: NewsTopic = VALID_TOPICS.has(rawTopic) ? rawTopic : "all";

  const cacheKey = `${region}:${topic}`;
  const cached = globalNewsCache.get(cacheKey);
  if (!options.forceRefresh && cached && Date.now() - cached.fetchedAt < CACHE_TTL_MS) {
    return cached.data;
  }

  const targetFeeds =
    region === "all"
      ? GLOBAL_NEWS_FEEDS
      : GLOBAL_NEWS_FEEDS.filter((f) => f.region === region);

  const [rssResults, indiaNews, globalNews] = await Promise.all([
    Promise.allSettled(targetFeeds.map((f) => fetchRssOutletNews(f))),
    region === "global"
      ? Promise.resolve([] as MarketNewsItem[])
      : fetchGatewayNews(SYMBOL_NEWS_IDS.india, SYMBOL_NEWS_PAGE_SIZE),
    region === "india"
      ? Promise.resolve([] as MarketNewsItem[])
      : fetchGatewayNews(SYMBOL_NEWS_IDS.global, SYMBOL_NEWS_PAGE_SIZE),
  ]);

  const collected: GlobalMarketNewsItem[] = [];
  for (const res of rssResults) {
    if (res.status === "fulfilled") collected.push(...res.value);
  }
  // Region tagging stays per call: whatever the India request answered is an
  // India story and whatever the world request answered is a global one.
  for (const item of indiaNews) {
    collected.push({ ...item, region: "india" as const });
  }
  for (const item of globalNews) {
    collected.push({ ...item, region: "global" as const });
  }

  // Deduplicate by normalized title and sort newest-first
  const seen = new Set<string>();
  const deduped: GlobalMarketNewsItem[] = [];
  for (const item of collected) {
    const key = item.title.toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
    if (!key || seen.has(key)) continue;
    seen.add(key);
    deduped.push(item);
  }

  deduped.sort(byPublishedDesc);

  const regionFiltered =
    region === "all" ? deduped : deduped.filter((item) => item.region === region);

  const topicSorted =
    topic === "all"
      ? regionFiltered
      : [
          ...regionFiltered.filter((item) => item.topic === topic),
          ...regionFiltered.filter((item) => item.topic !== topic),
        ];

  let finalItems: GlobalMarketNewsItem[];
  if (region === "all") {
    const indiaTop = topicSorted.filter((i) => i.region === "india").slice(0, 12);
    const globalTop = topicSorted.filter((i) => i.region === "global").slice(0, 12);
    finalItems = [...indiaTop, ...globalTop].sort(byPublishedDesc);
  } else {
    finalItems = topicSorted.slice(0, 18);
  }

  const providers = Array.from(new Set(finalItems.map((i) => i.publisher)));
  const response: GlobalMarketNewsResponse = {
    as_of: new Date().toISOString(),
    region,
    topic,
    providers,
    summary: summarizeSentiment(finalItems),
    india_count: finalItems.filter((i) => i.region === "india").length,
    global_count: finalItems.filter((i) => i.region === "global").length,
    headlines: finalItems,
  };

  globalNewsCache.set(cacheKey, { data: response, fetchedAt: Date.now() });
  return response;
}
