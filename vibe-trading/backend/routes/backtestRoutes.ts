import { Router } from "express";
import { BacktestValidationError, sanitizeBacktestParams } from "../services/backtestEngine.ts";
import { coreLakeSimulate } from "../services/coreClient.ts";
import { ensureSeededRuns, getStoredRun, listStoredRuns, type StoredRun } from "../services/backtestData.ts";
import { SYNTHETIC_SOURCE, UNAVAILABLE_SOURCE } from "../../shared/format.ts";
import { asyncHandler, isHtmlNav } from "../utils/http.ts";

/**
 * A run is report-worthy only when it completed on real (non-synthetic,
 * non-unavailable) data with actual provenance. The builder stamps
 * `report_worthy`/`data_status`/`source_by_symbol`; fall back to status +
 * sources for older stored payloads.
 */
function isReportWorthy(run: StoredRun): boolean {
  const data = run.data as Record<string, unknown>;
  if (data.report_worthy === false) return false;
  if (run.status !== "completed" || data.status === "unavailable" || data.data_status === "unavailable") return false;
  const bySymbol = data.source_by_symbol as Record<string, string> | undefined;
  const sources = new Set<string>([
    ...(bySymbol ? Object.values(bySymbol) : []),
    ...(typeof data.source === "string" ? [data.source] : []),
  ]);
  if (sources.size === 0) return data.report_worthy === true;
  return ![...sources].some((s) => s === SYNTHETIC_SOURCE || s === UNAVAILABLE_SOURCE || s === "unknown");
}

export function createBacktestRouter(): Router {
  const router = Router();

  router.post(
    "/api/backtest/simulate",
    asyncHandler(async (req, res) => {
      const payload =
        req.body && typeof req.body === "object" && !Array.isArray(req.body)
          ? (req.body as Record<string, unknown>)
          : {};
      try {
        // P2: execution lives on core (POST /api/lake/simulate). The BFF
        // keeps sanitizeBacktestParams for the 400 surface only; core owns
        // bar loading, warmup slicing, and the simulation itself.
        const params = sanitizeBacktestParams(payload);
        const { body, httpStatus, detail } = await coreLakeSimulate(
          params as unknown as Record<string, unknown>,
        );
        if (httpStatus === 400) {
          return res.status(400).json({ detail: detail ?? "Invalid backtest parameters." });
        }
        if (!body || body.ok === false) {
          return res.status(503).json({
            detail: "core lake simulate unreachable",
            error: "lake_unavailable",
          });
        }
        res.json(body);
      } catch (err: unknown) {
        if (err instanceof BacktestValidationError) {
          return res.status(400).json({ detail: err.message });
        }
        res.status(500).json({ detail: "Failed to run backtest simulation." });
      }
    }),
  );

  router.get(
    "/runs",
    asyncHandler(async (req, res) => {
      await ensureSeededRuns();
      const limit = Number(req.query.limit) || 100;
      res.json(listStoredRuns(limit));
    }),
  );

  router.get(
    "/runs/:id",
    asyncHandler(async (req, res, next) => {
      if (isHtmlNav(req)) return next();
      await ensureSeededRuns();
      const run = getStoredRun(req.params.id);
      if (!run) return res.status(404).json({ detail: `Run ${req.params.id} not found` });
      res.json(run.data);
    }),
  );

  router.get(
    "/runs/:id/preview",
    asyncHandler(async (req, res) => {
      await ensureSeededRuns();
      const run = getStoredRun(req.params.id);
      if (!run) return res.status(404).json({ detail: "Run not found" });
      res.json({
        metrics: run.data.metrics ?? null,
        equity_curve: run.data.equity_curve ?? [],
        // Honest gating (Inc4d/F12): only a completed run on real data is
        // report-worthy. Unavailable/synthetic runs stay out of reports.
        report_worthy: isReportWorthy(run),
      });
    }),
  );

  router.get(
    "/runs/:id/code",
    asyncHandler(async (req, res) => {
      await ensureSeededRuns();
      const run = getStoredRun(req.params.id);
      if (!run) return res.status(404).json({ detail: "Run not found" });
      res.json(run.codeFiles);
    }),
  );

  router.get(
    "/runs/:id/factor",
    asyncHandler(async (req, res) => {
      await ensureSeededRuns();
      const run = getStoredRun(req.params.id);
      if (!run) return res.status(404).json({ detail: "Run not found" });
      res.json(run.factorReport);
    }),
  );

  router.get(
    "/runs/:id/attribution",
    asyncHandler(async (req, res) => {
      await ensureSeededRuns();
      const run = getStoredRun(req.params.id);
      if (!run) return res.status(404).json({ detail: "Run not found" });
      res.json(run.attribution);
    }),
  );

  router.get(
    "/runs/:id/pine",
    asyncHandler(async (req, res) => {
      await ensureSeededRuns();
      const run = getStoredRun(req.params.id);
      if (!run) return res.status(404).json({ detail: "Run not found" });
      res.json({ exists: true, content: run.pineScript });
    }),
  );

  router.get(
    "/runs/:id/positions/sectors",
    asyncHandler(async (req, res) => {
      await ensureSeededRuns();
      const run = getStoredRun(req.params.id);
      if (!run) return res.status(404).json({ detail: "Run not found" });
      res.json(run.sectorMap);
    }),
  );

  return router;
}
