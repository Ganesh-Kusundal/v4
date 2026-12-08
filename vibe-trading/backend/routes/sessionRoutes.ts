import crypto from "node:crypto";
import { Router } from "express";
import multer from "multer";
import {
  attachSessionSse,
  attachSwarmSse,
  autoTitleSession,
  cancelSessionRun,
  cancelSwarmRun,
  createSession,
  createSwarmRun,
  deleteSession,
  getSession,
  getSwarmRun,
  listSessions,
  listSwarmRuns,
  persistSessionById,
  renameSession,
  resumeSwarmRun,
  sendSessionMessage,
} from "../services/geminiAgent.ts";
import { SWARM_PRESETS } from "../services/state.ts";
import { getSseTicketTtlMs, mintSseTicket } from "../services/config.ts";
import { listUploadedFiles, saveUploadedFile } from "../services/uploadStore.ts";
import { asyncHandler } from "../utils/http.ts";

const upload = multer({
  storage: multer.memoryStorage(),
  limits: { fileSize: 15 * 1024 * 1024 },
});

export function createSessionRouter(): Router {
  const router = Router();

  // Mint a single-use, short-lived SSE ticket stored server-side (config.ts).
  // The app.ts gate consumes it on the SSE endpoint; minting itself rides the
  // normal BFF auth gate (Bearer when a token is configured, loopback-only
  // otherwise), so an unauthenticated caller cannot obtain a ticket.
  router.post("/auth/sse-ticket", (_req, res) => {
    res.json({ ticket: mintSseTicket(), expires_in_ms: getSseTicketTtlMs() });
  });

  router.post("/upload", upload.single("file"), (req, res) => {
    if (!req.file) {
      res.status(400).json({ detail: "file is required" });
      return;
    }
    const saved = saveUploadedFile(req.file.buffer, req.file.originalname, req.file.mimetype);
    res.json({
      status: "ok",
      filename: saved.filename,
      file_path: saved.file_path,
      size_bytes: saved.size_bytes,
      mime_type: saved.mime_type,
    });
  });

  router.get("/uploads", (_req, res) => {
    res.json({ files: listUploadedFiles() });
  });

  // --- Sessions & AI Agent SSE ---

  router.get("/sessions", (_req, res) => {
    res.json(listSessions());
  });

  router.post("/sessions", (req, res) => {
    const title = typeof req.body?.title === "string" ? req.body.title : "";
    res.json(createSession(title));
  });

  router.delete("/sessions/:sid", (req, res) => {
    deleteSession(req.params.sid);
    res.json({ status: "ok" });
  });

  router.patch("/sessions/:sid", (req, res) => {
    const ok = renameSession(req.params.sid, String(req.body?.title ?? ""));
    if (!ok) return res.status(404).json({ detail: "Session not found" });
    res.json({ status: "ok" });
  });

  router.post(
    "/sessions/:sid/title/auto",
    asyncHandler(async (req, res) => {
      const title = await autoTitleSession(req.params.sid);
      res.json({ status: "ok", title });
    }),
  );

  router.get("/sessions/:sid/messages", (req, res) => {
    const s = getSession(req.params.sid);
    res.json(s?.messages ?? []);
  });

  router.post("/sessions/:sid/messages", (req, res) => {
    const content = String(req.body?.content ?? "").trim();
    if (!content) return res.status(400).json({ detail: "Message content is required" });
    res.json(sendSessionMessage(req.params.sid, content));
  });

  router.post("/sessions/:sid/cancel", (req, res) => {
    cancelSessionRun(req.params.sid);
    res.json({ status: "ok" });
  });

  router.get("/sessions/:sid/events", (req, res) => {
    const rawAfter =
      req.query["Last-Event-ID"] ?? req.query.after ?? req.headers["last-event-id"];
    const afterId =
      typeof rawAfter === "string" && rawAfter.trim() ? Number(rawAfter) : undefined;
    attachSessionSse(req.params.sid, res, afterId);
  });

  // --- Session Goals ---

  router.get("/sessions/:sid/goal", (req, res) => {
    const s = getSession(req.params.sid);
    if (!s?.goal) return res.status(404).json({ detail: "No active goal" });
    res.json(s.goal);
  });

  router.post("/sessions/:sid/goal", (req, res) => {
    const s = getSession(req.params.sid);
    if (!s) return res.status(404).json({ detail: "Session not found" });
    const now = new Date().toISOString();
    const goalId = `goal_${crypto.randomBytes(5).toString("hex")}`;
    const criteria = Array.isArray(req.body?.criteria)
      ? req.body.criteria.map((text: string, i: number) => ({
          criterion_id: `crit_${i + 1}`,
          goal_id: goalId,
          session_id: s.session_id,
          text: String(text),
          required: true,
          status: "pending",
          created_at: now,
          updated_at: now,
        }))
      : [];
    s.goal = {
      goal: {
        goal_id: goalId,
        session_id: s.session_id,
        status: "active",
        objective: String(req.body?.objective ?? ""),
        ui_summary: String(req.body?.ui_summary ?? req.body?.objective ?? ""),
        source: "user",
        protocol: String(req.body?.protocol ?? "standard"),
        risk_tier: String(req.body?.risk_tier ?? "research_general"),
        tokens_used: 0,
        turns_used: 0,
        time_used_seconds: 0,
        budget_wrapup_sent: false,
        created_at: now,
        updated_at: now,
      },
      claims: [],
      criteria,
      evidence: [],
      evidence_count: 0,
    };
    persistSessionById(s.session_id);
    res.json(s.goal);
  });

  router.patch("/sessions/:sid/goal", (req, res) => {
    const s = getSession(req.params.sid);
    if (!s?.goal) return res.status(404).json({ detail: "No active goal" });
    const g = s.goal.goal as Record<string, unknown>;
    if (req.body?.objective) g.objective = req.body.objective;
    if (req.body?.ui_summary) g.ui_summary = req.body.ui_summary;
    g.updated_at = new Date().toISOString();
    persistSessionById(s.session_id);
    res.json({ goal: g, snapshot: s.goal });
  });

  router.post("/sessions/:sid/goal/evidence", (req, res) => {
    const s = getSession(req.params.sid);
    if (!s?.goal) return res.status(404).json({ detail: "No active goal" });
    const now = new Date().toISOString();
    const ev = {
      evidence_id: `ev_${crypto.randomBytes(4).toString("hex")}`,
      goal_id: (s.goal.goal as Record<string, unknown>).goal_id,
      session_id: s.session_id,
      text: String(req.body?.text ?? ""),
      evidence_type: String(req.body?.evidence_type ?? "note"),
      symbol_universe: req.body?.symbol_universe ?? [],
      benchmark: req.body?.benchmark ?? [],
      assumptions: req.body?.assumptions ?? {},
      retrieved_at: now,
      freshness_status: "fresh",
      verification_status: "verified",
      contradicts_claim_ids: [],
      created_at: now,
    };
    (s.goal.evidence as Array<unknown>).push(ev);
    s.goal.evidence_count = (s.goal.evidence as Array<unknown>).length;
    persistSessionById(s.session_id);
    res.json({ evidence: ev, snapshot: s.goal });
  });

  router.patch("/sessions/:sid/goal/status", (req, res) => {
    const s = getSession(req.params.sid);
    if (!s?.goal) return res.status(404).json({ detail: "No active goal" });
    const g = s.goal.goal as Record<string, unknown>;
    if (req.body?.status) g.status = req.body.status;
    if (req.body?.recap !== undefined) g.recap = req.body.recap;
    g.updated_at = new Date().toISOString();
    persistSessionById(s.session_id);
    res.json({ goal: g, snapshot: s.goal });
  });

  // --- Swarm ---

  router.get("/swarm/presets", (_req, res) => {
    res.json(SWARM_PRESETS);
  });

  router.get("/swarm/runs", (_req, res) => {
    res.json(listSwarmRuns());
  });

  router.post("/swarm/runs", (req, res) => {
    const presetName = String(req.body?.preset_name ?? SWARM_PRESETS[0].name);
    const userVars = (req.body?.user_vars ?? {}) as Record<string, string>;
    res.json(createSwarmRun(presetName, userVars));
  });

  router.get("/swarm/runs/:id", (req, res) => {
    const run = getSwarmRun(req.params.id);
    if (!run) return res.status(404).json({ detail: "Swarm run not found" });
    res.json(run);
  });

  router.get("/swarm/runs/:id/events", (req, res) => {
    attachSwarmSse(req.params.id, res);
  });

  router.post("/swarm/runs/:id/cancel", (req, res) => {
    cancelSwarmRun(req.params.id);
    res.json({ status: "ok" });
  });

  router.post("/swarm/runs/:id/retry", (req, res) => {
    const wantResume = req.query.resume === "true" || req.body?.resume === true;
    if (wantResume) {
      const resumed = resumeSwarmRun(req.params.id);
      if (resumed) {
        const current = getSwarmRun(req.params.id);
        res.json({ ...resumed, preset_name: current?.preset_name ?? SWARM_PRESETS[0].name });
        return;
      }
    }
    const old = getSwarmRun(req.params.id);
    const created = createSwarmRun(
      old?.preset_name ?? SWARM_PRESETS[0].name,
      (old?.user_vars as Record<string, string>) ?? {},
    );
    res.json({ ...created, preset_name: old?.preset_name ?? SWARM_PRESETS[0].name });
  });

  return router;
}
