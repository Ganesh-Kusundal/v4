import { Router } from "express";
import {
  applyIntradayStateIntents,
  buildBlankFreshDay,
  buildDemoScenario,
  calculatePositionPlan,
  cancelOrder,
  classifyMacroSentiment,
  confirmOrder,
  createIndianCandidateInWorkspace,
  evaluateCandidateFilters,
  getServerIntradayState,
  getServerIntradayWorkspace,
  hydrateIntradayWorkspace,
  proposeOrder,
  refreshIndianCandidateInWorkspace,
  refreshIndianCandidatesInWorkspace,
  setServerIntradayState,
  syncServerHeatmapFromIndianMarket,
  type CandidateSource,
  type CatalystType,
  type IntradayEdgeState,
  type JournalEntry,
  type StockCandidate,
} from "../services/intradayEdge.ts";
import {
  getIndianSectorHeatmap,
  getIntradayMarketBreadth,
  getMacroVolatilitySeries,
} from "../services/marketData.ts";
import { asyncHandler } from "../utils/http.ts";

export function createIntradayRouter(): Router {
  const router = Router();

  router.get(
    "/api/intraday/macro-volatility",
    asyncHandler(async (req, res) => {
      const days = Math.max(7, Math.min(90, Number(req.query.days) || 30));
      res.json(await getMacroVolatilitySeries(days));
    }),
  );

  router.get("/api/intraday/demos", (_req, res) => {
    res.json({
      active_banking: { ...hydrateIntradayWorkspace(buildDemoScenario("active_banking")), demo: true },
      no_trade: { ...hydrateIntradayWorkspace(buildDemoScenario("no_trade")), demo: true },
    });
  });

  router.get("/api/intraday/state", (_req, res) => {
    res.json(getServerIntradayWorkspace());
  });

  router.put("/api/intraday/state", (req, res) => {
    const body = req.body;
    if (!body || typeof body !== "object" || !body.tradingDay || !Array.isArray(body.candidates)) {
      return res.status(400).json({ detail: "Invalid intraday workspace payload." });
    }
    // W1C T2: intents only. Computed/measured fields in the client body
    // (restrictions, gate flags, derived plan numbers) are ignored and the
    // server's measured copy is retained.
    const sanitized = applyIntradayStateIntents(getServerIntradayState(), body);
    const hydrated = setServerIntradayState(sanitized);
    res.json(hydrated);
  });

  router.post("/api/intraday/demo", (req, res) => {
    const mode = req.body?.mode;
    if (mode === "fresh") {
      const prevJournal = Array.isArray(req.body?.journalEntries)
        ? (req.body.journalEntries as JournalEntry[])
        : [];
      const archivedDays = Array.isArray(req.body?.archivedDays)
        ? (req.body.archivedDays as Array<{ date: string; symbols: string[] }>)
        : [];
      const fresh = setServerIntradayState(buildBlankFreshDay(prevJournal, archivedDays));
      return res.json(fresh);
    }
    if (mode === "active_banking" || mode === "no_trade") {
      const loaded = setServerIntradayState(buildDemoScenario(mode));
      return res.json({ ...loaded, demo: true });
    }
    return res.status(400).json({ detail: "Invalid demo mode. Expected active_banking, no_trade, or fresh." });
  });

  router.post("/api/intraday/evaluate", (req, res) => {
    const candidate = req.body?.candidate as StockCandidate | undefined;
    if (!candidate || typeof candidate.symbol !== "string" || !candidate.filters) {
      return res.status(400).json({ detail: "Candidate object with symbol and filters is required." });
    }
    const evaluated = evaluateCandidateFilters(candidate);
    const plan = calculatePositionPlan(
      candidate.positionPlan?.totalCapital ?? 100_000,
      candidate.positionPlan?.maxRiskPct ?? 1,
      candidate.positionPlan?.plannedEntry ?? candidate.currentPrice,
      candidate.positionPlan?.plannedStopLoss ?? Math.max(1, candidate.currentPrice * 0.99),
      candidate.positionPlan?.keyLevelsNote ?? "",
      {
        productMode: candidate.positionPlan?.productMode ?? "MIS",
        plannedTarget: candidate.positionPlan?.plannedTarget,
        tickSize: candidate.positionPlan?.tickSize ?? candidate.intradaySnapshot?.tickSize,
        side: candidate.positionPlan?.side ?? "LONG",
      },
    );
    res.json({
      filters: evaluated.filters,
      summary: evaluated.summary,
      positionPlan: plan,
    });
  });

  router.post("/api/intraday/macro-sentiment", (req, res) => {
    const body = req.body ?? {};
    const sentiment = classifyMacroSentiment({
      usMarketsChangePct: Number(body.usMarketsChangePct ?? 0),
      giftNiftyBias: body.giftNiftyBias === "Positive" || body.giftNiftyBias === "Negative" ? body.giftNiftyBias : "Flat",
      crudeOilTrend: body.crudeOilTrend === "Up" || body.crudeOilTrend === "Down" ? body.crudeOilTrend : "Flat",
      dollarIndexTrend: body.dollarIndexTrend === "Up" || body.dollarIndexTrend === "Down" ? body.dollarIndexTrend : "Flat",
    });
    res.json({ overallSentiment: sentiment });
  });

  router.get(
    "/api/intraday/heatmap",
    asyncHandler(async (_req, res) => {
      res.json(await getIndianSectorHeatmap());
    }),
  );

  router.get(
    "/api/intraday/breadth",
    asyncHandler(async (_req, res) => {
      res.json(await getIntradayMarketBreadth());
    }),
  );

  router.post(
    "/api/intraday/sync-heatmap",
    asyncHandler(async (_req, res) => {
      res.json(await syncServerHeatmapFromIndianMarket());
    }),
  );

  router.post(
    "/api/intraday/candidates/from-symbol",
    asyncHandler(async (req, res) => {
      const symbol = typeof req.body?.symbol === "string" ? req.body.symbol.trim() : "";
      if (!symbol) {
        return res.status(400).json({ detail: "Ticker symbol is required." });
      }
      const sector = typeof req.body?.sector === "string" ? req.body.sector.trim() : undefined;
      const source = typeof req.body?.source === "string" ? (req.body.source as CandidateSource) : undefined;
      const catalystType =
        typeof req.body?.catalystType === "string" ? (req.body.catalystType as CatalystType) : undefined;
      const catalystDescription =
        typeof req.body?.catalystDescription === "string" ? req.body.catalystDescription : undefined;
      const orbMinutes = req.body?.orbMinutes === 30 ? 30 : req.body?.orbMinutes === 15 ? 15 : undefined;

      const result = await createIndianCandidateInWorkspace({
        symbol,
        sector,
        source,
        catalystType,
        catalystDescription,
        orbMinutes,
      });
      res.json(result);
    }),
  );

  router.post(
    "/api/intraday/candidates/refresh",
    asyncHandler(async (req, res) => {
      const rawIds = req.body?.candidateIds;
      const candidateIds = Array.isArray(rawIds)
        ? rawIds.filter((v): v is string => typeof v === "string" && v.trim().length > 0)
        : undefined;
      const result = await refreshIndianCandidatesInWorkspace(candidateIds);
      res.json(result);
    }),
  );

  router.post(
    "/api/intraday/candidates/:id/refresh",
    asyncHandler(async (req, res) => {
      const id = typeof req.params?.id === "string" ? req.params.id.trim() : "";
      if (!id) {
        return res.status(400).json({ detail: "Candidate ID is required." });
      }
      const result = await refreshIndianCandidateInWorkspace(id);
      if (!result) {
        return res.status(404).json({ detail: `Candidate '${id}' not found in workspace.` });
      }
      res.json(result);
    }),
  );

  router.post(
    "/api/intraday/orders/propose",
    asyncHandler(async (req, res) => {
      const candidateId = typeof req.body?.candidateId === "string" ? req.body.candidateId.trim() : "";
      if (!candidateId) {
        return res.status(400).json({ detail: "candidateId is required." });
      }
      const result = await proposeOrder(candidateId);
      if (!result.ok) {
        return res.status(result.status).json({ detail: result.detail });
      }
      res.json({ token: result.token, expiresAt: result.expiresAt, summary: result.summary });
    }),
  );

  router.post(
    "/api/intraday/orders/confirm",
    asyncHandler(async (req, res) => {
      const token = typeof req.body?.token === "string" ? req.body.token.trim() : "";
      if (!token) {
        return res.status(400).json({ detail: "token is required." });
      }
      const result = await confirmOrder(token);
      if (!result.ok) {
        // Inc2a: surface uncertain vs rejected so clients reconcile instead
        // of blindly re-proposing (202 + state=uncertain on lost response).
        return res.status(result.status).json({ detail: result.detail, state: result.state });
      }
      res.json({ orderId: result.orderId, status: result.status, workspace: result.workspace });
    }),
  );

  router.post(
    "/api/intraday/orders/cancel",
    asyncHandler(async (req, res) => {
      const candidateId = typeof req.body?.candidateId === "string" ? req.body.candidateId.trim() : "";
      if (!candidateId) {
        return res.status(400).json({ detail: "candidateId is required." });
      }
      const result = await cancelOrder(candidateId);
      if (!result.ok) {
        return res.status(result.status).json({ detail: result.detail, state: result.state });
      }
      res.json(result.workspace);
    }),
  );

  return router;
}
