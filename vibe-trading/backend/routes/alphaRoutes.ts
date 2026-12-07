import { Router } from "express";
import {
  ALPHA_CATALOG,
  attachAlphaStream,
  getAlphaJob,
  getAlphaReadiness,
  startAlphaBenchJob,
  startAlphaCompareJob,
} from "../services/alphaZoo.ts";

export function createAlphaRouter(): Router {
  const router = Router();

  router.get("/alpha/readiness", (_req, res) => {
    res.json(getAlphaReadiness());
  });

  router.get("/alpha/list", (req, res) => {
    const zoo = req.query.zoo ? String(req.query.zoo) : undefined;
    const theme = req.query.theme ? String(req.query.theme) : undefined;
    const universe = req.query.universe ? String(req.query.universe) : undefined;
    const limit = req.query.limit ? Number(req.query.limit) : 100;
    let items = ALPHA_CATALOG;
    if (zoo && zoo !== "all") items = items.filter((a) => a.zoo === zoo);
    if (theme && theme !== "all") items = items.filter((a) => a.theme.includes(theme));
    if (universe && universe !== "all") items = items.filter((a) => a.universe.includes(universe));
    const sliced = items.slice(0, limit);
    res.json({
      status: "ok",
      alphas: sliced.map(({ source_code: _sc, base_ic: _ic, base_ir: _ir, ...summary }) => summary),
      total: items.length,
      returned: sliced.length,
      truncated: sliced.length < items.length,
    });
  });

  router.post("/alpha/bench", (req, res) => {
    const jobId = startAlphaBenchJob(req.body ?? {});
    res.json({ status: "ok", job_id: jobId });
  });

  router.get("/alpha/bench/:jobId", (req, res) => {
    const snap = getAlphaJob("bench", req.params.jobId);
    if (!snap) return res.status(404).json({ detail: "Bench job not found" });
    res.json(snap);
  });

  router.get("/alpha/bench/:jobId/stream", (req, res) => {
    attachAlphaStream("bench", req.params.jobId, res);
  });

  router.post("/alpha/compare", (req, res) => {
    const jobId = startAlphaCompareJob(req.body ?? {});
    res.json({ status: "ok", job_id: jobId });
  });

  router.get("/alpha/compare/:jobId", (req, res) => {
    const snap = getAlphaJob("compare", req.params.jobId);
    if (!snap) return res.status(404).json({ detail: "Compare job not found" });
    res.json(snap);
  });

  router.get("/alpha/compare/:jobId/stream", (req, res) => {
    attachAlphaStream("compare", req.params.jobId, res);
  });

  router.get("/alpha/:alphaId", (req, res) => {
    const alpha = ALPHA_CATALOG.find((a) => a.id === req.params.alphaId);
    if (!alpha) return res.status(404).json({ detail: "Alpha not found" });
    res.json({
      status: "ok",
      alpha: {
        id: alpha.id,
        zoo: alpha.zoo,
        module_path: `alpha_zoo/${alpha.zoo}/${alpha.id}.py`,
        meta: {
          nickname: alpha.nickname,
          theme: alpha.theme,
          universe: alpha.universe,
          decay_horizon: alpha.decay_horizon,
          min_warmup_bars: alpha.min_warmup_bars,
          formula_latex: alpha.formula_latex,
          description: alpha.description,
        },
      },
      source_code: alpha.source_code,
    });
  });

  return router;
}
