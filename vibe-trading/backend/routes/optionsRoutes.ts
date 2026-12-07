import { Router } from "express";
import {
  gatewayExpiredCandles,
  gatewayExpiredFutures,
  gatewayExpiredOptions,
  gatewayFutures,
  type GatewayCallOutcome,
} from "../services/gateway.ts";
import {
  analyzeOptionsPayoff,
  compareOptionsStrategies,
  computeVolatilitySurface,
  diagnoseVolatilitySurface,
  generateOptionsChain,
} from "../services/optionsMath.ts";
import { asyncHandler } from "../utils/http.ts";

export function createOptionsRouter(): Router {
  const router = Router();

  router.post("/options/payoff", (req, res) => {
    res.json(analyzeOptionsPayoff(req.body ?? {}));
  });

  router.post("/options/strategy-compare", (req, res) => {
    res.json(compareOptionsStrategies(req.body ?? {}));
  });

  router.post("/options/volatility-surface", (req, res) => {
    res.json(computeVolatilitySurface(req.body ?? {}));
  });

  router.post("/options/volatility-surface/diagnostics", (req, res) => {
    res.json(diagnoseVolatilitySurface(req.body ?? {}));
  });

  router.get(
    "/options/chain",
    asyncHandler(async (req, res) => {
      const ticker = String(req.query.ticker ?? "AAPL");
      const expiration = req.query.expiration ? Number(req.query.expiration) : undefined;
      const nearSpotCount = req.query.near_spot_count ? Number(req.query.near_spot_count) : 12;
      res.json(await generateOptionsChain(ticker, expiration, nearSpotCount));
    }),
  );

  router.get(
    "/options/futures",
    asyncHandler(async (req, res) => {
      const underlying = String(req.query.ticker ?? req.query.underlying ?? "").trim();
      if (!underlying) {
        res.status(400).json({ error: "ticker query parameter is required" });
        return;
      }
      const broker =
        typeof req.query.broker === "string" && req.query.broker.trim()
          ? req.query.broker.trim()
          : undefined;
      const outcome: GatewayCallOutcome = { reached: false };
      const data = await gatewayFutures(underlying, broker, outcome);
      if (!data) {
        res.status(outcome.status === 404 ? 404 : 503).json({
          error: outcome.message ?? "Futures chain unavailable",
        });
        return;
      }
      res.json(data);
    }),
  );

  router.get(
    "/options/expired/options",
    asyncHandler(async (req, res) => {
      const underlying = String(req.query.ticker ?? req.query.underlying ?? "").trim();
      const expiry = String(req.query.expiry ?? "").trim();
      if (!underlying || !expiry) {
        res.status(400).json({ error: "ticker and expiry query parameters are required" });
        return;
      }
      const broker =
        typeof req.query.broker === "string" && req.query.broker.trim()
          ? req.query.broker.trim()
          : undefined;
      const outcome: GatewayCallOutcome = { reached: false };
      const data = await gatewayExpiredOptions(underlying, expiry, broker, outcome);
      if (!data) {
        res.status(outcome.status === 404 ? 404 : 503).json({
          error: outcome.message ?? "Expired options unavailable",
        });
        return;
      }
      res.json(data);
    }),
  );

  router.get(
    "/options/expired/futures",
    asyncHandler(async (req, res) => {
      const underlying = String(req.query.ticker ?? req.query.underlying ?? "").trim();
      const expiry = String(req.query.expiry ?? "").trim();
      if (!underlying || !expiry) {
        res.status(400).json({ error: "ticker and expiry query parameters are required" });
        return;
      }
      const broker =
        typeof req.query.broker === "string" && req.query.broker.trim()
          ? req.query.broker.trim()
          : undefined;
      const outcome: GatewayCallOutcome = { reached: false };
      const data = await gatewayExpiredFutures(underlying, expiry, broker, outcome);
      if (!data) {
        res.status(outcome.status === 404 ? 404 : 503).json({
          error: outcome.message ?? "Expired futures unavailable",
        });
        return;
      }
      res.json(data);
    }),
  );

  router.get(
    "/options/expired/candles",
    asyncHandler(async (req, res) => {
      const key = String(req.query.key ?? "").trim();
      const interval = String(req.query.interval ?? "day").trim() || "day";
      const from = String(req.query.from ?? "").trim();
      const to = String(req.query.to ?? "").trim();
      if (!key || !from || !to) {
        res.status(400).json({ error: "key, from, and to query parameters are required" });
        return;
      }
      const broker =
        typeof req.query.broker === "string" && req.query.broker.trim()
          ? req.query.broker.trim()
          : undefined;
      const outcome: GatewayCallOutcome = { reached: false };
      const data = await gatewayExpiredCandles(key, interval, from, to, broker, outcome);
      if (!data) {
        res.status(outcome.status === 404 ? 404 : 503).json({
          error: outcome.message ?? "Expired contract candles unavailable",
        });
        return;
      }
      res.json(data);
    }),
  );

  return router;
}
