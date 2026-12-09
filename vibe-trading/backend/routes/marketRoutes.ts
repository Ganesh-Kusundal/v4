import { Router } from "express";
import {
  gatewayHistory,
  gatewayIndexId,
  gatewayInstrumentsResolve,
  gatewayInstrumentsSearch,
  gatewaySymbol,
  type GatewayCallOutcome,
} from "../services/gateway.ts";
import { coreUniverseSymbols } from "../services/coreClient.ts";
import {
  computeCorrelationAnalysis,
  getIndianIntradayScreener,
  getIndianSectorHeatmap,
  getMarketOverview,
  getGatewayQuoteSummary,
  loadMarketSeries,
  type OhlcvBar,
} from "../services/marketData.ts";
import { getGlobalMarketNews, getMarketSentiment } from "../services/marketNews.ts";
import {
  getAutoSyncStatus,
  getDatalakeCandles,
  syncDatalakeGaps,
} from "../services/duckdbService.ts";
import { asyncHandler, isHtmlNav } from "../utils/http.ts";

const CANDLE_RANGE_DAYS: Record<string, number> = {
  "1M": 22,
  "3M": 63,
  "6M": 126,
  "1Y": 252,
  ALL: 365,
};

const INTRADAY_RANGE_DAYS: Record<string, number> = {
  "1D": 1,
  "3D": 3,
  "5D": 5,
  "1M": 22,
};

const INTRADAY_INTERVALS = new Set(["1m", "5m", "15m"]);
const IST_OFFSET_MS = 5.5 * 3600 * 1000;

function formatIstBarTime(raw: number | string): string | null {
  const ms =
    typeof raw === "number"
      ? raw < 10_000_000_000
        ? raw * 1000
        : raw
      : Date.parse(String(raw));
  if (!Number.isFinite(ms)) return null;
  const ist = new Date(ms + IST_OFFSET_MS);
  const y = ist.getUTCFullYear();
  const m = String(ist.getUTCMonth() + 1).padStart(2, "0");
  const d = String(ist.getUTCDate()).padStart(2, "0");
  const hh = String(ist.getUTCHours()).padStart(2, "0");
  const mm = String(ist.getUTCMinutes()).padStart(2, "0");
  return `${y}-${m}-${d} ${hh}:${mm}`;
}

export interface MarketRouterDeps {
  loadSeries?: typeof loadMarketSeries;
  loadDatalakeCandles?: typeof getDatalakeCandles;
  loadGatewayHistory?: typeof gatewayHistory;
}

export function createMarketRouter(deps: MarketRouterDeps = {}): Router {
  const router = Router();
  const loadSeries = deps.loadSeries ?? loadMarketSeries;
  const loadDatalakeCandles = deps.loadDatalakeCandles ?? getDatalakeCandles;
  const loadGatewayHistory = deps.loadGatewayHistory ?? gatewayHistory;

  router.get(
    "/api/market/overview",
    asyncHandler(async (req, res) => {
      const range = String(req.query.range ?? "3M");
      const market = String(req.query.market ?? "IN");
      res.json(await getMarketOverview(range, market));
    }),
  );

  router.get(
    "/api/market/quote",
    asyncHandler(async (req, res) => {
      const symbol = String(req.query.symbol ?? "").trim();
      const market = String(req.query.market ?? "GLOBAL").toUpperCase() === "IN" ? "IN" : "GLOBAL";
      if (!symbol) {
        res.status(400).json({ error: "symbol query parameter is required" });
        return;
      }
      res.json(await getGatewayQuoteSummary(symbol, market));
    }),
  );

  router.get(
    "/api/market/candles",
    asyncHandler(async (req, res) => {
      const symbol = String(req.query.symbol ?? "").trim();
      if (!symbol) {
        res.status(400).json({ error: "symbol query parameter is required" });
        return;
      }
      const interval = (String(req.query.interval ?? "1d").trim().toLowerCase() || "1d");
      const rawRange = String(req.query.range ?? (INTRADAY_INTERVALS.has(interval) ? "5D" : "6M")).trim();
      const normalizedRange = rawRange.toUpperCase();

      if (INTRADAY_INTERVALS.has(interval)) {
        const tradingDays = INTRADAY_RANGE_DAYS[normalizedRange] ?? 5;
        const range = normalizedRange in INTRADAY_RANGE_DAYS ? normalizedRange : rawRange || "5D";
        const toIso = new Date().toISOString();
        const fromIso = new Date(
          Date.now() - Math.max(tradingDays + 6, 12) * 86_400_000,
        ).toISOString();

        const [gwRes, lakeRes] = await Promise.allSettled([
          loadGatewayHistory(symbol, interval, fromIso, toIso),
          loadDatalakeCandles(symbol, tradingDays, { interval }),
        ]);

        const merged = new Map<string, OhlcvBar>();
        let hasLake = false;
        let hasGateway = false;

        if (lakeRes.status === "fulfilled" && lakeRes.value.bars.length > 0) {
          for (const bar of lakeRes.value.bars) {
            if (bar.time && Number.isFinite(bar.close) && bar.close > 0) {
              merged.set(bar.time, bar);
              hasLake = true;
            }
          }
        }

        if (gwRes.status === "fulfilled" && gwRes.value && Array.isArray(gwRes.value.bars)) {
          for (const rawBar of gwRes.value.bars) {
            const time = formatIstBarTime(rawBar.t);
            if (!time || !Number.isFinite(rawBar.c) || rawBar.c <= 0) continue;
            merged.set(time, {
              time,
              open: rawBar.o,
              high: rawBar.h,
              low: rawBar.l,
              close: rawBar.c,
              volume: rawBar.v ?? 0,
            });
            hasGateway = true;
          }
        }

        let bars = Array.from(merged.values()).sort((a, b) => a.time.localeCompare(b.time));
        if (bars.length > 0) {
          const uniqueDates = Array.from(new Set(bars.map((b) => b.time.slice(0, 10))));
          if (uniqueDates.length > tradingDays) {
            const keepDates = new Set(uniqueDates.slice(-tradingDays));
            bars = bars.filter((b) => keepDates.has(b.time.slice(0, 10)));
          }
        }

        const source =
          bars.length === 0
            ? "unavailable"
            : hasGateway && hasLake
              ? "gateway+datalake"
              : hasGateway
                ? "gateway"
                : "datalake";

        res.json({ symbol, range, interval, source, bars });
        return;
      }

      const days = CANDLE_RANGE_DAYS[normalizedRange] ?? 126;
      const range = normalizedRange in CANDLE_RANGE_DAYS ? normalizedRange : rawRange || "6M";
      let result = await loadSeries(symbol, days, { allowSyntheticFallback: false });
      if (result.bars.length === 0 || result.source === "unavailable") {
        try {
          const lake = await loadDatalakeCandles(symbol, days);
          if (lake.bars.length > 0) {
            result = lake;
          }
        } catch {
          // Keep original unavailable result when local DuckDB fallback fails.
        }
      }
      res.json({ symbol, range, interval, source: result.source, bars: result.bars });
    }),
  );

  router.get(
    "/api/market/indian-heatmap",
    asyncHandler(async (_req, res) => {
      res.json(await getIndianSectorHeatmap());
    }),
  );

  router.get(
    "/api/market/indian-screener",
    asyncHandler(async (_req, res) => {
      res.json(await getIndianIntradayScreener());
    }),
  );

  router.get(
    "/api/market/sentiment",
    asyncHandler(async (req, res) => {
      const symbol = typeof req.query.symbol === "string" ? req.query.symbol : undefined;
      const topic = typeof req.query.topic === "string" ? req.query.topic : "all";
      const forceRefresh = req.query.refresh === "1" || req.query.refresh === "true";
      res.json(await getMarketSentiment({ symbol, topic, forceRefresh }));
    }),
  );

  router.get(
    "/api/market/global-news",
    asyncHandler(async (req, res) => {
      const region = typeof req.query.region === "string" ? req.query.region : "all";
      const topic = typeof req.query.topic === "string" ? req.query.topic : "all";
      const forceRefresh = req.query.refresh === "1" || req.query.refresh === "true";
      res.json(await getGlobalMarketNews({ region, topic, forceRefresh }));
    }),
  );

  router.get(
    "/api/instruments/search",
    asyncHandler(async (req, res) => {
      const q = String(req.query.q ?? "").trim();
      if (!q) {
        res.status(400).json({ error: "q query parameter is required" });
        return;
      }
      const assetClass =
        typeof req.query.asset_class === "string" && req.query.asset_class.trim()
          ? req.query.asset_class.trim()
          : undefined;
      const limit = Math.min(Math.max(Number(req.query.limit) || 50, 1), 200);
      const outcome: GatewayCallOutcome = { reached: false };
      const items = await gatewayInstrumentsSearch(q, assetClass, limit, outcome);
      if (items !== null) {
        res.json({ query: q, count: items.length, items });
        return;
      }

      const qUpper = q.toUpperCase();
      const wantedAsset = assetClass?.toLowerCase();
      const indexNames = [
        "NIFTY",
        "BANKNIFTY",
        "SENSEX",
        "NIFTY IT",
        "NIFTY AUTO",
        "NIFTY PHARMA",
        "NIFTY FMCG",
        "NIFTY METAL",
        "NIFTY ENERGY",
        "NIFTY REALTY",
        "INDIAVIX",
      ];
      const coreSyms = (await coreUniverseSymbols("nifty500", 2_000).catch(() => null)) ?? [];
      const fallbackItems: Array<Record<string, unknown>> = [];
      const seenIds = new Set<string>();

      for (const idxSym of indexNames) {
        if (wantedAsset && wantedAsset !== "index") continue;
        if (!idxSym.includes(qUpper)) continue;
        const iid = gatewayIndexId(idxSym) ?? `IDX:${idxSym}`;
        if (seenIds.has(iid)) continue;
        seenIds.add(iid);
        fallbackItems.push({
          instrument_id: iid,
          symbol: idxSym,
          exchange: "IDX",
          asset_class: "index",
          expiry: null,
          strike: null,
          right: null,
          lot_size: null,
          lot_size_by_broker: {},
          brokers: [],
        });
      }

      for (const eqSym of coreSyms) {
        if (wantedAsset && wantedAsset !== "equity") continue;
        if (!eqSym.includes(qUpper)) continue;
        const iid = gatewaySymbol(eqSym) ?? `NSE:${eqSym}`;
        if (seenIds.has(iid)) continue;
        seenIds.add(iid);
        fallbackItems.push({
          instrument_id: iid,
          symbol: eqSym,
          exchange: "NSE",
          asset_class: "equity",
          expiry: null,
          strike: null,
          right: null,
          lot_size: 1,
          lot_size_by_broker: {},
          brokers: [],
        });
      }

      fallbackItems.sort((a, b) => {
        const symA = String(a.symbol);
        const symB = String(b.symbol);
        const rankA = symA === qUpper ? 0 : symA.startsWith(qUpper) ? 1 : 2;
        const rankB = symB === qUpper ? 0 : symB.startsWith(qUpper) ? 1 : 2;
        if (rankA !== rankB) return rankA - rankB;
        return symA.localeCompare(symB);
      });

      const sliced = fallbackItems.slice(0, limit);
      res.json({ query: q, count: sliced.length, items: sliced });
    }),
  );

  router.get(
    "/api/instruments/resolve",
    asyncHandler(async (req, res) => {
      const q = String(req.query.q ?? req.query.symbol ?? "").trim();
      if (!q) {
        res.status(400).json({ error: "q query parameter is required" });
        return;
      }
      const assetClass =
        typeof req.query.asset_class === "string" && req.query.asset_class.trim()
          ? req.query.asset_class.trim()
          : undefined;
      const outcome: GatewayCallOutcome = { reached: false };
      const resolved = await gatewayInstrumentsResolve(q, assetClass, outcome);
      if (!resolved) {
        res.status(outcome.status === 404 ? 404 : 503).json({
          error: outcome.message ?? "Instrument resolution unavailable",
        });
        return;
      }
      res.json(resolved);
    }),
  );

  router.get(
    "/correlation/analysis",
    asyncHandler(async (req, res) => {
      const codes = String(req.query.codes ?? "RELIANCE,TCS,HDFCBANK,ICICIBANK,INFY,NIFTY");
      const days = Math.max(30, Math.min(730, Number(req.query.days) || 180));
      const method = req.query.method === "spearman" ? "spearman" : "pearson";
      const includeRegime = req.query.include_regime !== "false";
      const data = await computeCorrelationAnalysis(codes, days, method, includeRegime);
      res.json(data);
    }),
  );

  router.get(
    "/correlation/regime",
    asyncHandler(async (req, res) => {
      const codes = String(req.query.codes ?? "RELIANCE,TCS,HDFCBANK,NIFTY");
      const days = Math.max(30, Math.min(730, Number(req.query.days) || 180));
      const data = await computeCorrelationAnalysis(codes, days, "pearson", true);
      res.json(data.regime);
    }),
  );

  router.get(
    "/correlation",
    asyncHandler(async (req, res, next) => {
      if (isHtmlNav(req)) return next();
      const codes = String(req.query.codes ?? "RELIANCE,TCS,HDFCBANK,NIFTY");
      const days = Math.max(30, Math.min(730, Number(req.query.days) || 180));
      const method = req.query.method === "spearman" ? "spearman" : "pearson";
      const data = await computeCorrelationAnalysis(codes, days, method, false);
      res.json(data.correlation);
    }),
  );

  router.get(
    "/api/datalake/sync-status",
    (_req, res) => {
      res.json({ ok: true, gap_sync_status: getAutoSyncStatus() });
    },
  );

  router.post(
    "/api/datalake/sync",
    asyncHandler(async (req, res) => {
      const body = (req.body ?? {}) as Record<string, unknown>;
      const symbols = Array.isArray(body.symbols)
        ? body.symbols.map((s) => String(s).trim()).filter(Boolean)
        : undefined;
      const lookback_days =
        body.lookback_days !== undefined ? Number(body.lookback_days) : undefined;
      const dry_run = body.dry_run === true;
      const wait = body.wait === true;
      res.json(await syncDatalakeGaps({ symbols, lookback_days, dry_run, wait }));
    }),
  );

  return router;
}
