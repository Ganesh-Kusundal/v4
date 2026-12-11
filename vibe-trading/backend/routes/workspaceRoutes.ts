import crypto from "node:crypto";
import { Router } from "express";
import { GoogleGenAI } from "@google/genai";
import { coreHealthReady } from "../services/coreClient.ts";
import { gatewayHealth } from "../services/gateway.ts";
import { callOpenRouterCompletion, fetchOpenRouterModels, isConfiguredApiKey } from "../services/openrouter.ts";
import {
  channelState,
  customProviders,
  liveRuntimeState,
  clearProviderApiKey,
  getLlmSettingsSnapshot,
  getProviderApiKey,
  llmSettingsState,
  setProviderApiKey,
  pixelOfficeState,
  researchArtifacts,
  scheduledRuns,
} from "../services/state.ts";
import { confirmOrder } from "../services/intradayEdge.ts";
import { confirmOrderProposal, getStoredOrderProposal } from "../services/orderProposals.ts";
import { fetchGeminiModelIds } from "../services/geminiModels.ts";
import { asyncHandler } from "../utils/http.ts";
import {
  persistChannelSettings,
  persistCustomProviders,
  persistLlmSettings,
  persistProviderKeys,
} from "../services/settingsPersistence.ts";
import {
  persistResearchArtifact,
  persistScheduledRun,
  persistScheduledRunDelete,
} from "../services/researchPersistence.ts";
import { persistPixelOffice } from "../services/pixelPersistence.ts";
import { entityPersistence } from "../services/entityPersistence.ts";
import { APP_VERSION } from "../services/version.ts";

export function createWorkspaceRouter(): Router {
  const router = Router();

  // --- Health & System ---

  router.get(
    "/api/health",
    asyncHandler(async (_req, res) => {
      // Probe budgets sized for loaded services (core health measured at
      // ~9.5s under load): 1.5s budgets reported healthy-but-slow
      // dependencies as down. Parallel probes bound wall time by the max.
      const [gateway, core] = await Promise.all([
        gatewayHealth(5000),
        coreHealthReady(10000),
      ]);
      res.json({
        status: gateway.ready && !entityPersistence.isDegraded() ? "ok" : "degraded",
        version: APP_VERSION,
        bff: { ok: true },
        persistence: {
          degraded: entityPersistence.isDegraded(),
          pending: entityPersistence.pendingCount(),
          dropped: entityPersistence.droppedCount(),
        },
        gateway,
        core,
      });
    }),
  );

  router.get("/api/system/update", (_req, res) => {
    res.json({
      current_version: APP_VERSION,
      latest_version: APP_VERSION,
      available: false,
      method: "container",
    });
  });

  // --- Shared order confirmation (chat proposals + intraday proposals) ---
  router.post(
    "/api/orders/confirm",
    asyncHandler(async (req, res) => {
      const token = typeof req.body?.token === "string" ? req.body.token.trim() : "";
      if (!token) {
        return res.status(400).json({ detail: "token is required." });
      }
      // W1C T3: one confirm path. An intraday proposal confirmed here goes
      // through the intraday confirm (gate/price recheck + ACTIVE marking);
      // chat proposals use the shared path directly.
      const peeked = getStoredOrderProposal(token);
      if (peeked?.source === "intraday") {
        const intraday = await confirmOrder(token);
        if (!intraday.ok) {
          return res.status(intraday.status).json({ detail: intraday.detail, state: intraday.state });
        }
        return res.json({
          order_id: intraday.orderId,
          status: intraday.status,
          proposal_id: peeked.proposalId ?? null,
          source: peeked.source,
          workspace: intraday.workspace,
        });
      }
      const result = await confirmOrderProposal(token);
      if (!result.ok) {
        return res.status(result.status).json({ detail: result.detail, state: result.state });
      }
      res.json({
        order_id: result.orderId,
        status: result.status,
        proposal_id: result.proposal.proposalId ?? null,
        source: result.proposal.source,
      });
    }),
  );

  // --- Pixel Office ---

  router.get("/api/pixel-office", (_req, res) => {
    res.json(pixelOfficeState);
  });

  router.post("/api/pixel-office/actions", (req, res) => {
    const action = req.body?.action;
    const args = (req.body?.arguments ?? {}) as Record<string, unknown>;
    if (action === "create") {
      const assigned =
        typeof args.assigned_to === "string" && args.assigned_to ? args.assigned_to : null;
      pixelOfficeState.tasks.unshift({
        id: String(args.task_id || `task_${crypto.randomBytes(4).toString("hex")}`),
        title: String(args.title || "Untitled Task"),
        description: String(args.description || ""),
        priority: (args.priority as "low" | "normal" | "high") || "normal",
        assigned_to: assigned,
        status: assigned ? "assigned" : "queued",
        result: "",
      });
    } else if (action === "assign") {
      const t = pixelOfficeState.tasks.find((x) => x.id === args.task_id);
      if (t) {
        t.assigned_to = args.agent_id ? String(args.agent_id) : null;
        t.status = t.assigned_to ? "assigned" : "queued";
      }
    } else if (action === "complete") {
      const t = pixelOfficeState.tasks.find((x) => x.id === args.task_id);
      if (t) {
        t.status = "completed";
        t.result = String(args.result || "Completed");
      }
    } else if (action === "rank") {
      const ag = pixelOfficeState.agents.find((x) => x.id === args.agent_id);
      if (ag && args.rank) ag.rank = args.rank as "Operator" | "Senior" | "Lead";
    }
    for (const ag of pixelOfficeState.agents) {
      ag.load = pixelOfficeState.tasks.filter(
        (t) => t.assigned_to === ag.id && t.status !== "completed",
      ).length;
    }
    persistPixelOffice();
    res.json(pixelOfficeState);
  });

  // --- Research Artifacts ---

  router.get("/api/research-artifacts", (req, res) => {
    const q = String(req.query.query ?? "").toLowerCase();
    const filtered = researchArtifacts.filter(
      (a) =>
        !q ||
        a.subject.toLowerCase().includes(q) ||
        a.universe.toLowerCase().includes(q) ||
        a.content.toLowerCase().includes(q),
    );
    res.json({ count: filtered.length, artifacts: filtered });
  });

  router.post("/api/research-artifacts", (req, res) => {
    const artifactId = String(
      req.body?.artifact_id || `art_${crypto.randomBytes(4).toString("hex")}`,
    );
    const existing = researchArtifacts.filter((a) => a.artifact_id === artifactId);
    const prev = existing[existing.length - 1] ?? null;
    const content = String(req.body?.content ?? "");
    const rev = {
      revision_id: `rev_${crypto.randomBytes(5).toString("hex")}`,
      artifact_id: artifactId,
      revision_number: prev ? prev.revision_number + 1 : 1,
      previous_revision_id: prev?.revision_id ?? null,
      subject: String(req.body?.subject ?? prev?.subject ?? "Untitled Research Artifact"),
      universe: String(req.body?.universe ?? prev?.universe ?? "US Equities"),
      content,
      content_hash: crypto.createHash("sha256").update(content).digest("hex"),
      provenance_hash: crypto.createHash("sha256").update(artifactId + content).digest("hex"),
      identity_hash: crypto.createHash("sha256").update(artifactId).digest("hex"),
      data_as_of: String(req.body?.data_as_of ?? new Date().toISOString().slice(0, 10)),
      created_at: new Date().toISOString(),
      evidence: Array.isArray(req.body?.evidence) ? req.body.evidence : [],
      // Honest defaults: nothing is verified or complete merely because a
      // revision was saved, and missing evidence is derived, not asserted.
      evidence_missing:
        !(Array.isArray(req.body?.evidence) && req.body.evidence.length > 0),
      verification_status: String(req.body?.verification_status ?? "unverified"),
      completeness: String(req.body?.completeness ?? "unknown"),
      hypothesis_id: req.body?.hypothesis_id ?? null,
      goal_id: req.body?.goal_id ?? null,
      session_id: req.body?.session_id ?? null,
      run_id: req.body?.run_id ?? null,
    };
    researchArtifacts.push(rev);
    persistResearchArtifact(rev);
    res.json({ revision: rev, created: true });
  });

  router.get("/api/research-artifacts/revision/:revisionId", (req, res) => {
    const rev = researchArtifacts.find((a) => a.revision_id === req.params.revisionId);
    if (!rev) return res.status(404).json({ detail: "Revision not found" });
    res.json({ revision: rev });
  });

  // Real revision comparison: both revisions must exist and belong to the
  // named artifact (previously missing ids silently fell back to the first
  // seeded artifact, the diff was every line of `to` re-prefixed with "+",
  // and evidence/metadata were reported as eternally unchanged).
  type ArtifactRevision = (typeof researchArtifacts)[number];
  function lineDiff(fromLines: string[], toLines: string[]): { diff: string[]; truncated: boolean } {
    const MAX_CELLS = 1_000_000;
    if (fromLines.length * toLines.length > MAX_CELLS) {
      return { diff: [], truncated: true };
    }
    // LCS table over lines; backtrack into a unified-style diff.
    const rows = fromLines.length + 1;
    const cols = toLines.length + 1;
    const lcs = new Uint32Array(rows * cols);
    for (let i = fromLines.length - 1; i >= 0; i--) {
      for (let j = toLines.length - 1; j >= 0; j--) {
        lcs[i * cols + j] =
          fromLines[i] === toLines[j]
            ? lcs[(i + 1) * cols + j + 1] + 1
            : Math.max(lcs[(i + 1) * cols + j], lcs[i * cols + j + 1]);
      }
    }
    const diff: string[] = [];
    let i = 0;
    let j = 0;
    while (i < fromLines.length && j < toLines.length) {
      if (fromLines[i] === toLines[j]) {
        diff.push(` ${fromLines[i]}`);
        i++;
        j++;
      } else if (lcs[(i + 1) * cols + j] >= lcs[i * cols + j + 1]) {
        diff.push(`-${fromLines[i]}`);
        i++;
      } else {
        diff.push(`+${toLines[j]}`);
        j++;
      }
    }
    while (i < fromLines.length) diff.push(`-${fromLines[i++]}`);
    while (j < toLines.length) diff.push(`+${toLines[j++]}`);
    return { diff, truncated: false };
  }

  function newlineStyle(content: string): string {
    return content.includes("\r\n") ? "crlf" : "lf";
  }

  function buildArtifactComparison(artifactId: string, from: ArtifactRevision, to: ArtifactRevision) {
    const fromLines = from.content.split(/\r?\n/);
    const toLines = to.content.split(/\r?\n/);
    const { diff, truncated } = lineDiff(fromLines, toLines);
    const keyOf = (item: unknown) => JSON.stringify(item);
    const fromKeys = from.evidence.map(keyOf);
    const toKeys = to.evidence.map(keyOf);
    const pool = new Map<string, number>();
    for (const k of fromKeys) pool.set(k, (pool.get(k) ?? 0) + 1);
    const added: Array<Record<string, unknown>> = [];
    let unchanged = 0;
    to.evidence.forEach((item, idx) => {
      const k = toKeys[idx];
      const available = pool.get(k) ?? 0;
      if (available > 0) {
        pool.set(k, available - 1);
        unchanged++;
      } else {
        added.push(item);
      }
    });
    const toPool = new Map<string, number>();
    for (const k of toKeys) toPool.set(k, (toPool.get(k) ?? 0) + 1);
    const removed = from.evidence.filter((item) => {
      const k = keyOf(item);
      const available = toPool.get(k) ?? 0;
      if (available > 0) {
        toPool.set(k, available - 1);
        return false;
      }
      return true;
    });
    const sameMultiset = added.length === 0 && removed.length === 0;
    const orderChanged =
      sameMultiset && fromKeys.some((k, idx) => k !== toKeys[idx]);
    const metadata: Record<string, { from: unknown; to: unknown }> = {};
    for (const field of [
      "subject", "universe", "data_as_of", "verification_status", "completeness",
      "hypothesis_id", "goal_id", "session_id", "run_id",
    ] as const) {
      if (from[field] !== to[field]) metadata[field] = { from: from[field], to: to[field] };
    }
    return {
      artifact_id: artifactId,
      from: {
        revision_id: from.revision_id,
        revision_number: from.revision_number,
        created_at: from.created_at,
        content_hash: from.content_hash,
        provenance_hash: from.provenance_hash,
      },
      to: {
        revision_id: to.revision_id,
        revision_number: to.revision_number,
        created_at: to.created_at,
        content_hash: to.content_hash,
        provenance_hash: to.provenance_hash,
      },
      content: {
        changed: from.content !== to.content,
        from_hash: from.content_hash,
        to_hash: to.content_hash,
        from_line_count: fromLines.length,
        to_line_count: toLines.length,
        from_newline_style: newlineStyle(from.content),
        to_newline_style: newlineStyle(to.content),
        diff,
        truncated,
      },
      evidence: {
        added,
        removed,
        unchanged_count: unchanged,
        order_changed: orderChanged,
        changed: added.length > 0 || removed.length > 0 || orderChanged,
      },
      metadata,
    };
  }

  function findArtifactRevisionPair(req: { params: { artifactId: string }; query: Record<string, unknown> }) {
    const fromId = typeof req.query.from_revision_id === "string" ? req.query.from_revision_id : "";
    const toId = typeof req.query.to_revision_id === "string" ? req.query.to_revision_id : "";
    const belongs = (revId: string) =>
      researchArtifacts.find(
        (a) => a.revision_id === revId && a.artifact_id === req.params.artifactId,
      );
    const from = fromId ? belongs(fromId) : undefined;
    const to = toId ? belongs(toId) : undefined;
    return from && to ? { from, to } : null;
  }

  router.get("/api/research-artifacts/:artifactId/compare", (req, res) => {
    const pair = findArtifactRevisionPair(req);
    if (!pair) {
      return res.status(404).json({
        detail: "Both revisions must exist and belong to this artifact (from_revision_id, to_revision_id).",
      });
    }
    res.json({ comparison: buildArtifactComparison(req.params.artifactId, pair.from, pair.to) });
  });

  router.get("/api/research-artifacts/:artifactId/export", (req, res) => {
    const revs = researchArtifacts.filter((a) => a.artifact_id === req.params.artifactId);
    const latest = revs[revs.length - 1];
    if (!latest) return res.status(404).json({ detail: "Artifact not found" });
    const fmt = req.query.format === "markdown" ? "markdown" : "json";
    const wantsComparison =
      req.query.from_revision_id !== undefined || req.query.to_revision_id !== undefined;
    if (wantsComparison) {
      const pair = findArtifactRevisionPair(req);
      if (!pair) {
        return res.status(404).json({
          detail: "Both revisions must exist and belong to this artifact (from_revision_id, to_revision_id).",
        });
      }
      const comparison = buildArtifactComparison(req.params.artifactId, pair.from, pair.to);
      const content =
        fmt === "markdown"
          ? [
              `# Research revision comparison`,
              ``,
              `- Artifact: ${comparison.artifact_id}`,
              `- From: r${comparison.from.revision_number} (${comparison.from.revision_id})`,
              `- To: r${comparison.to.revision_number} (${comparison.to.revision_id})`,
              ``,
              ...comparison.content.diff,
              ...(comparison.content.truncated ? [``, `(diff truncated: too many lines to diff exactly)`] : []),
            ].join("\n") + "\n"
          : JSON.stringify(comparison, null, 2);
      res.json({
        filename: `${latest.artifact_id}-comparison.${fmt === "markdown" ? "md" : "json"}`,
        media_type: fmt === "markdown" ? "text/markdown" : "application/json",
        content,
        sha256: crypto.createHash("sha256").update(content).digest("hex"),
      });
      return;
    }
    const content = fmt === "markdown" ? latest.content : JSON.stringify(latest, null, 2);
    res.json({
      filename: `${latest.artifact_id}.${fmt === "markdown" ? "md" : "json"}`,
      media_type: fmt === "markdown" ? "text/markdown" : "application/json",
      content,
      sha256: crypto.createHash("sha256").update(content).digest("hex"),
    });
  });

  router.get("/api/research-artifacts/:artifactId", (req, res) => {
    const revs = researchArtifacts.filter((a) => a.artifact_id === req.params.artifactId);
    if (revs.length === 0) return res.status(404).json({ detail: "Artifact not found" });
    res.json({ artifact: revs[revs.length - 1], revisions: revs });
  });

  // No Research Lab surface: its jobs returned canned quantitative results
  // (hardcoded Sharpe/drawdown/walk-forward folds) and a fabricated CSV
  // report regardless of the requested run, parameters or costs. There is
  // no cost-sensitivity/walk-forward/replay engine in this build, so the
  // routes are absent (404) rather than dishonest. Saved backtest runs
  // remain available through Backtesting Lab / Reports.

  // --- Scheduled Runs ---

  // Next-fire computation for scheduled records. The stored schedule is an
  // interval-ms string or a 5-field cron evaluated on the wall clock of the
  // run's IANA timezone — compute the real next fire time (epoch ms) from
  // that instead of the previous now+1h fabrication (which was also in
  // seconds while the UI read milliseconds). Returns null when no fire
  // time can be derived (invalid expression/timezone, or none before end).
  function parseCronField(field: string, min: number, max: number): Set<number> | null {
    const values = new Set<number>();
    for (const atom of field.split(",")) {
      const [base, stepRaw] = atom.split("/");
      const step = stepRaw === undefined ? 1 : Number(stepRaw);
      if (!Number.isInteger(step) || step < 1) return null;
      let lo: number;
      let hi: number;
      if (base === "*") {
        lo = min;
        hi = max;
      } else if (/^\d+$/.test(base)) {
        lo = Number(base);
        hi = stepRaw === undefined ? lo : max;
      } else {
        const m = /^(\d+)-(\d+)$/.exec(base);
        if (!m) return null;
        lo = Number(m[1]);
        hi = Number(m[2]);
      }
      if (lo < min || hi > max || lo > hi) return null;
      for (let v = lo; v <= hi; v += step) values.add(v);
    }
    return values.size > 0 ? values : null;
  }

  function tzWallParts(epochMs: number, tz: string) {
    const parts = new Intl.DateTimeFormat("en-US", {
      timeZone: tz,
      hourCycle: "h23",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    }).formatToParts(new Date(epochMs));
    const get = (type: string) => Number(parts.find((p) => p.type === type)?.value ?? "0");
    return {
      year: get("year"),
      month: get("month"),
      day: get("day"),
      hour: get("hour") % 24,
      minute: get("minute"),
      second: get("second"),
    };
  }

  function tzOffsetMs(epochMs: number, tz: string): number {
    const w = tzWallParts(epochMs, tz);
    const wallAsUtc = Date.UTC(w.year, w.month - 1, w.day, w.hour, w.minute, w.second);
    return wallAsUtc - Math.floor(epochMs / 1000) * 1000;
  }

  function wallClockToEpochMs(
    year: number, month: number, day: number, hour: number, minute: number, tz: string,
  ): number {
    let epoch = Date.UTC(year, month - 1, day, hour, minute, 0);
    for (let i = 0; i < 2; i++) {
      epoch = Date.UTC(year, month - 1, day, hour, minute, 0) - tzOffsetMs(epoch, tz);
    }
    return epoch;
  }

  function computeNextRunAt(
    scheduleRaw: unknown,
    timezoneRaw: unknown,
    endAtRaw: unknown,
    nowMs = Date.now(),
  ): number | null {
    const schedule = typeof scheduleRaw === "string" ? scheduleRaw.trim() : "";
    if (!schedule) return null;
    const endMs =
      typeof endAtRaw === "number" && Number.isFinite(endAtRaw)
        ? endAtRaw < 1e11
          ? endAtRaw * 1000
          : endAtRaw
        : null;
    if (/^[1-9][0-9]*$/.test(schedule)) {
      const candidate = nowMs + Number(schedule);
      return endMs !== null && candidate > endMs ? null : candidate;
    }
    const fields = schedule.split(/\s+/);
    if (fields.length !== 5) return null;
    const [minuteSet, hourSet, domSet, monthSet, dowSet] = [
      parseCronField(fields[0], 0, 59),
      parseCronField(fields[1], 0, 23),
      parseCronField(fields[2], 1, 31),
      parseCronField(fields[3], 1, 12),
      (() => {
        const dow = parseCronField(fields[4].replace(/(^|,)(7)([,]|$)/g, (_m, a, _s, b) => `${a}0${b}`), 0, 6);
        return dow;
      })(),
    ] as Array<Set<number> | null>;
    if (!minuteSet || !hourSet || !domSet || !monthSet || !dowSet) return null;
    const tz = typeof timezoneRaw === "string" && timezoneRaw.trim() ? timezoneRaw.trim() : "UTC";
    let nowWall: ReturnType<typeof tzWallParts>;
    try {
      nowWall = tzWallParts(nowMs, tz);
    } catch {
      return null;
    }
    const domRestricted = fields[2] !== "*";
    const dowRestricted = fields[4] !== "*";
    const hours = [...hourSet].sort((a, b) => a - b);
    const minutes = [...minuteSet].sort((a, b) => a - b);
    for (let dayOffset = 0; dayOffset <= 366; dayOffset++) {
      const dayUtc = new Date(Date.UTC(nowWall.year, nowWall.month - 1, nowWall.day + dayOffset));
      const year = dayUtc.getUTCFullYear();
      const month = dayUtc.getUTCMonth() + 1;
      const day = dayUtc.getUTCDate();
      if (!monthSet.has(month)) continue;
      const domMatch = domSet.has(day);
      const dowMatch = dowSet.has(dayUtc.getUTCDay());
      const dayMatches =
        domRestricted && dowRestricted ? domMatch || dowMatch : domMatch && dowMatch;
      if (!dayMatches) continue;
      for (const hour of hours) {
        for (const minute of minutes) {
          const candidate = wallClockToEpochMs(year, month, day, hour, minute, tz);
          if (candidate <= nowMs) continue;
          if (endMs !== null && candidate > endMs) return null;
          const back = tzWallParts(candidate, tz);
          if (
            back.year !== year || back.month !== month || back.day !== day ||
            back.hour !== hour || back.minute !== minute
          ) {
            continue; // wall time skipped by a DST transition
          }
          return candidate;
        }
      }
    }
    return null;
  }

  router.get("/scheduled-runs", (_req, res) => {
    res.json(scheduledRuns);
  });

  router.post("/scheduled-runs", (req, res) => {
    const item = {
      id: `sched_${crypto.randomBytes(4).toString("hex")}`,
      prompt: String(req.body?.prompt ?? ""),
      title: String(req.body?.title || "Scheduled Research"),
      source_type: "prompt",
      playbook_slug: null,
      end_at: req.body?.end_at ?? null,
      schedule: String(req.body?.schedule ?? "0 8 * * 1-5"),
      timezone: req.body?.timezone ?? "America/New_York",
      next_run_at: computeNextRunAt(
        req.body?.schedule ?? "0 8 * * 1-5",
        req.body?.timezone ?? "America/New_York",
        req.body?.end_at ?? null,
      ),
      status: "pending",
      created_at: Math.floor(Date.now() / 1000),
      last_run_at: null,
      consecutive_failures: 0,
      last_error: null,
      failure_kind: null,
      config: req.body?.config && typeof req.body.config === "object" ? req.body.config : {},
      delivery_channel: req.body?.delivery_channel ?? null,
      delivery_target: req.body?.delivery_target ?? null,
      delivery_target_ref: req.body?.delivery_target_ref ?? null,
      delivery_target_label: req.body?.delivery_target ?? null,
      delivery_format: req.body?.delivery_format ?? null,
      protect_pdf: Boolean(req.body?.protect_pdf),
      delivery_status: "none",
      delivery_error: null,
      delivery_updated_at: null,
      delivery_attempts: 0,
      delivery_provider_message_id: null,
      last_verdict: null,
    };
    scheduledRuns.unshift(item);
    persistScheduledRun(item);
    res.json(item);
  });

  router.patch("/scheduled-runs/:id", (req, res) => {
    const item = scheduledRuns.find((r) => r.id === req.params.id);
    if (!item) return res.status(404).json({ detail: "Not found" });
    Object.assign(item, req.body ?? {});
    if (
      req.body?.schedule !== undefined ||
      req.body?.timezone !== undefined ||
      req.body?.end_at !== undefined
    ) {
      item.next_run_at = computeNextRunAt(item.schedule, item.timezone, item.end_at);
    }
    persistScheduledRun(item);
    res.json(item);
  });

  router.delete("/scheduled-runs/:id", (req, res) => {
    const idx = scheduledRuns.findIndex((r) => r.id === req.params.id);
    if (idx >= 0) {
      scheduledRuns.splice(idx, 1);
      persistScheduledRunDelete(req.params.id);
    }
    res.status(204).end();
  });

  // No scheduled-research proposal surface: no producer emits
  // `scheduled_research.proposal` events in this build, and the old
  // commit/discard endpoints fabricated a committed/discarded result
  // without creating or deleting any scheduled run. Absent (404).

  // No history-job runner, data scanner, or history-storage service exists in
  // this build: every /data/* route used to return hardcoded state or
  // fabricate a "completed" job, so the whole surface is absent (404) rather
  // than dishonest. The same applies to /settings/data-sources — no
  // Gildata/Tushare/Baostock adapter exists to configure.

  // --- Settings: LLM, Channels ---

  router.get("/settings/llm", (_req, res) => {
    res.json(getLlmSettingsSnapshot());
  });

  router.put("/settings/llm", (req, res) => {
    const body = (req.body ?? {}) as Record<string, unknown>;
    const invalid = (field: string) =>
      res.status(400).json({ detail: `invalid ${field}` });
    if (
      body.provider !== undefined &&
      (typeof body.provider !== "string" ||
        !llmSettingsState.providers.some((p) => p.name === body.provider))
    ) {
      return invalid("provider");
    }
    for (const field of ["base_url", "model_name", "reasoning_effort", "api_key"]) {
      if (body[field] !== undefined && typeof body[field] !== "string") return invalid(field);
    }
    for (const field of ["temperature", "timeout_seconds", "max_retries"]) {
      if (
        body[field] !== undefined &&
        (typeof body[field] !== "number" || !Number.isFinite(body[field]))
      ) {
        return invalid(field);
      }
    }
    if (body.clear_api_key !== undefined && typeof body.clear_api_key !== "boolean") {
      return invalid("clear_api_key");
    }
    const targetProvider =
      typeof req.body?.provider === "string" && req.body.provider.trim()
        ? req.body.provider.trim()
        : llmSettingsState.provider;
    const providerMeta = llmSettingsState.providers.find((p) => p.name === targetProvider);
    if (providerMeta) {
      llmSettingsState.provider = providerMeta.name;
      if (req.body?.base_url === undefined && req.body?.provider && req.body.provider !== llmSettingsState.provider) {
        llmSettingsState.base_url = providerMeta.default_base_url;
      }
    }
    if (typeof req.body?.base_url === "string" && req.body.base_url.trim()) {
      llmSettingsState.base_url = req.body.base_url.trim();
    } else if (providerMeta && req.body?.provider) {
      llmSettingsState.base_url = providerMeta.default_base_url;
    }
    if (typeof req.body?.model_name === "string" && req.body.model_name.trim()) {
      llmSettingsState.model_name = req.body.model_name.trim();
    } else if (providerMeta && req.body?.provider) {
      llmSettingsState.model_name = providerMeta.default_model;
    }
    if (req.body?.clear_api_key === true) {
      clearProviderApiKey(llmSettingsState.provider);
    } else if (typeof req.body?.api_key === "string" && req.body.api_key.trim()) {
      setProviderApiKey(llmSettingsState.provider, req.body.api_key);
    }
    if (req.body?.reasoning_effort !== undefined) {
      llmSettingsState.reasoning_effort = String(req.body.reasoning_effort);
    }
    if (typeof req.body?.temperature === "number" && Number.isFinite(req.body.temperature)) {
      llmSettingsState.temperature = req.body.temperature;
    }
    if (typeof req.body?.timeout_seconds === "number" && Number.isFinite(req.body.timeout_seconds)) {
      llmSettingsState.timeout_seconds = req.body.timeout_seconds;
    }
    if (typeof req.body?.max_retries === "number" && Number.isFinite(req.body.max_retries)) {
      llmSettingsState.max_retries = req.body.max_retries;
    }
    persistLlmSettings();
    persistProviderKeys();
    res.json(getLlmSettingsSnapshot());
  });

  router.post(
    "/settings/llm/models",
    asyncHandler(async (req, res) => {
      const provider =
        typeof req.body?.provider === "string" && req.body.provider.trim()
          ? req.body.provider.trim()
          : llmSettingsState.provider;

      if (provider === "openrouter") {
        const baseUrl =
          typeof req.body?.base_url === "string" && req.body.base_url.trim()
            ? req.body.base_url.trim()
            : llmSettingsState.base_url;
        const apiKey =
          typeof req.body?.api_key === "string" && isConfiguredApiKey(req.body.api_key)
            ? req.body.api_key.trim()
            : getProviderApiKey("openrouter");
        const catalog = await fetchOpenRouterModels({
          baseUrl,
          apiKey,
          refresh: Boolean(req.body?.refresh),
        });
        const models = req.body?.free_only ? catalog.free_models : catalog.models;
        return res.json({
          provider: "openrouter",
          models,
          free_models: catalog.free_models,
          source: catalog.source,
          warning_code: isConfiguredApiKey(apiKey) ? null : "api_key_required",
          effort_levels: catalog.effort_levels,
          default_effort_levels: catalog.default_effort_levels,
          model_labels: catalog.model_labels,
          model_details: catalog.model_details,
        });
      }

      // Real catalogue from the provider's models.list — never invented
      // names. No key or a failed fetch is an honest empty list + warning.
      const geminiKey =
        typeof req.body?.api_key === "string" && isConfiguredApiKey(req.body.api_key)
          ? req.body.api_key.trim()
          : getProviderApiKey("gemini");
      if (!isConfiguredApiKey(geminiKey)) {
        return res.json({
          provider: "gemini",
          models: [],
          free_models: [],
          source: "unavailable",
          warning_code: "api_key_required",
          effort_levels: {},
          default_effort_levels: {},
          model_labels: {},
        });
      }
      try {
        const models = await fetchGeminiModelIds(geminiKey);
        return res.json({
          provider: "gemini",
          models,
          free_models: [],
          source: "provider",
          warning_code: null,
          effort_levels: Object.fromEntries(models.map((m) => [m, []])),
          default_effort_levels: {},
          model_labels: Object.fromEntries(models.map((m) => [m, m])),
        });
      } catch {
        return res.json({
          provider: "gemini",
          models: [],
          free_models: [],
          source: "unavailable",
          warning_code: "provider_unreachable",
          effort_levels: {},
          default_effort_levels: {},
          model_labels: {},
        });
      }
    }),
  );

  router.post(
    "/settings/llm/test",
    asyncHandler(async (req, res) => {
      const provider =
        typeof req.body?.provider === "string" && req.body.provider.trim()
          ? req.body.provider.trim()
          : llmSettingsState.provider;
      const model =
        typeof req.body?.model_name === "string" && req.body.model_name.trim()
          ? req.body.model_name.trim()
          : llmSettingsState.model_name;
      const baseUrl =
        typeof req.body?.base_url === "string" && req.body.base_url.trim()
          ? req.body.base_url.trim()
          : llmSettingsState.base_url;
      const started = Date.now();

      try {
        if (provider === "openrouter") {
          const apiKey =
            typeof req.body?.api_key === "string" && isConfiguredApiKey(req.body.api_key)
              ? req.body.api_key.trim()
              : getProviderApiKey("openrouter");
          if (!isConfiguredApiKey(apiKey)) {
            return res.status(400).json({
              status: "error",
              provider,
              model,
              latency_ms: Date.now() - started,
              error: "OPENROUTER_API_KEY is not configured.",
            });
          }
          const result = await callOpenRouterCompletion({
            baseUrl,
            apiKey,
            model,
            messages: [{ role: "user", content: "Reply with OK." }],
            temperature: 0,
            maxTokens: 16,
            signal: AbortSignal.timeout(20_000),
          });
          return res.json({
            status: "ok",
            provider,
            model,
            latency_ms: Date.now() - started,
            response_preview: result.text || "OK",
            input_tokens: result.inputTokens,
            output_tokens: result.outputTokens,
          });
        }

        const geminiKey =
          typeof req.body?.api_key === "string" && isConfiguredApiKey(req.body.api_key)
            ? req.body.api_key.trim()
            : getProviderApiKey("gemini");
        if (!isConfiguredApiKey(geminiKey)) {
          return res.status(400).json({
            status: "error",
            provider,
            model,
            latency_ms: Date.now() - started,
            error: "GEMINI_API_KEY is not configured.",
          });
        }
        const ai = new GoogleGenAI({ apiKey: geminiKey });
        const resp = await ai.models.generateContent({
          model,
          contents: "Reply with OK.",
        });
        return res.json({
          status: "ok",
          provider,
          model,
          latency_ms: Date.now() - started,
          response_preview: (resp.text ?? "OK").trim().slice(0, 120),
        });
      } catch (err) {
        return res.status(502).json({
          status: "error",
          provider,
          model,
          latency_ms: Date.now() - started,
          error: err instanceof Error ? err.message : String(err),
        });
      }
    }),
  );

  // Never echo a stored key, and never trust a persisted api_key_configured
  // flag (rows saved before keys were actually stored claim true): derive it
  // from whether a key for this provider id is really configured.
  function publicCustomProvider(p: Record<string, unknown>) {
    const { api_key: _rawKey, ...rest } = p;
    return {
      ...rest,
      api_key_configured: isConfiguredApiKey(getProviderApiKey(String(p.id ?? ""))),
    };
  }

  router.get("/settings/custom-providers", (_req, res) => {
    res.json({ status: "ok", providers: customProviders.map(publicCustomProvider) });
  });

  // Real reachability probe: GET {base_url}/models (the OpenAI-compatible
  // endpoint these custom providers expose) with a 5s timeout. Any HTTP
  // response proves the server is up; non-2xx (bad key, missing route) is a
  // failed test reported with the real status — never a canned "OK".
  router.post(
    "/settings/custom-providers/test",
    asyncHandler(async (req, res) => {
      const started = Date.now();
      const baseUrlRaw = typeof req.body?.base_url === "string" ? req.body.base_url.trim() : "";
      if (!baseUrlRaw) {
        return res.status(400).json({ detail: "base_url is required." });
      }
      let baseUrl: URL;
      try {
        baseUrl = new URL(baseUrlRaw);
      } catch {
        return res.status(400).json({ detail: "base_url must be a valid URL." });
      }
      if (baseUrl.protocol !== "http:" && baseUrl.protocol !== "https:") {
        return res.status(400).json({ detail: "base_url must be http(s)." });
      }
      baseUrl.pathname = baseUrl.pathname.replace(/\/+$/, "");
      const probeUrl = `${baseUrl.origin}${baseUrl.pathname}/models`;
      const apiKey = typeof req.body?.api_key === "string" ? req.body.api_key.trim() : "";
      const headers: Record<string, string> = { Accept: "application/json" };
      if (apiKey) headers.Authorization = `Bearer ${apiKey}`;

      let resp: Response;
      try {
        resp = await fetch(probeUrl, {
          headers,
          signal: AbortSignal.timeout(5_000),
        });
      } catch (err) {
        return res.status(502).json({
          status: "error",
          ok: false,
          latency_ms: Date.now() - started,
          error: err instanceof Error ? err.message : String(err),
        });
      }
      const latencyMs = Date.now() - started;
      // Read at most 4 KiB for the preview instead of buffering the whole
      // (user-configured, unbounded) response body before slicing.
      let bodyText = "";
      if (resp.body) {
        const reader = resp.body.getReader();
        const decoder = new TextDecoder();
        let buffered = 0;
        try {
          while (buffered < 4096) {
            const { done, value } = await reader.read();
            if (done) break;
            buffered += value.byteLength;
            bodyText += decoder.decode(value, { stream: true });
            if (buffered >= 4096) await reader.cancel().catch(() => undefined);
          }
        } catch {
          // Preview falls back to whatever was read before the failure.
        }
        bodyText += decoder.decode();
      } else {
        bodyText = await resp.text().catch(() => "");
      }
      bodyText = bodyText.slice(0, 200);
      if (!resp.ok) {
        return res.status(502).json({
          status: "error",
          ok: false,
          http_status: resp.status,
          latency_ms: latencyMs,
          error: `Provider returned HTTP ${resp.status}`,
          response_preview: bodyText,
        });
      }
      res.json({
        status: "ok",
        ok: true,
        test_id: `test_${crypto.randomBytes(4).toString("hex")}`,
        http_status: resp.status,
        latency_ms: latencyMs,
        response_preview: bodyText || `HTTP ${resp.status}`,
      });
    }),
  );

  router.post("/settings/custom-providers", (req, res) => {
    const body = (req.body ?? {}) as Record<string, unknown>;
    for (const field of ["id", "label", "base_url", "model", "api_key"]) {
      if (body[field] !== undefined && typeof body[field] !== "string") {
        return res.status(400).json({ detail: `invalid ${field}` });
      }
    }
    const id =
      typeof body.id === "string" && body.id.trim()
        ? body.id.trim()
        : `prov_${crypto.randomBytes(4).toString("hex")}`;
    const apiKey = typeof body.api_key === "string" ? body.api_key.trim() : "";
    if (apiKey) {
      // Store the key in the same override map LLM settings use (persisted
      // via persistProviderKeys) — under this provider's id, so several
      // custom providers cannot overwrite each other's configuration.
      setProviderApiKey(id, apiKey);
      persistProviderKeys();
    }
    const fields = {
      label:
        typeof body.label === "string" && body.label.trim() ? body.label.trim() : "Custom",
      base_url: typeof body.base_url === "string" ? body.base_url.trim() : "",
      model: typeof body.model === "string" ? body.model.trim() : "",
      api_key_configured: isConfiguredApiKey(getProviderApiKey(id)),
    };
    const existing = customProviders.find((p) => p.id === id);
    const p = existing ?? { id, active: false };
    Object.assign(p, fields);
    // A re-saved row may carry a legacy raw key; the override map is the store.
    delete p.api_key;
    if (!existing) customProviders.push(p);
    persistCustomProviders();
    res.json({ status: "ok", provider: publicCustomProvider(p) });
  });

  router.post("/settings/custom-providers/:id/activate", (req, res) => {
    const target = customProviders.find((p) => p.id === req.params.id);
    if (!target) {
      return res.status(404).json({ detail: "Custom provider not found" });
    }
    for (const p of customProviders) {
      p.active = p === target;
      p.api_key_configured = isConfiguredApiKey(getProviderApiKey(String(p.id ?? "")));
    }
    // Custom providers are OpenAI-compatible endpoints, so activation routes
    // them through the openrouter-compatible path: apply base_url/model to
    // the live LLM settings and its stored key as the openrouter override.
    llmSettingsState.provider = "openrouter";
    if (typeof target.base_url === "string" && target.base_url.trim()) {
      llmSettingsState.base_url = target.base_url.trim();
    }
    if (typeof target.model === "string" && target.model.trim()) {
      llmSettingsState.model_name = target.model.trim();
    }
    const storedKey = getProviderApiKey(String(target.id ?? ""));
    if (isConfiguredApiKey(storedKey)) {
      setProviderApiKey("openrouter", storedKey);
      persistProviderKeys();
    }
    persistCustomProviders();
    persistLlmSettings();
    res.json({
      status: "ok",
      active_id: target.id,
      model: llmSettingsState.model_name,
      base_url: llmSettingsState.base_url,
      provider: publicCustomProvider(target),
    });
  });

  // No channel delivery adapter exists in this build: there is nothing to
  // start/stop, pair, or connection-test, so those routes are absent (404)
  // rather than fabricating ok:true. What remains is the persisted channel
  // configuration (settings kind "channels") plus an honest status surface.

  router.get("/channels/status", (_req, res) => {
    // Runtime flags are always false — no adapter is loaded. `enabled` still
    // reports the persisted user setting so config UIs can show intent.
    const channels = Object.fromEntries(
      Object.entries(channelState.channels).map(([name, cfg]) => [
        name,
        {
          ...cfg,
          configured: false,
          available: false,
          loaded: false,
          running: false,
        },
      ]),
    );
    res.json({
      running: false,
      inbound_queue: 0,
      outbound_queue: 0,
      session_count: 0,
      channels,
    });
  });

  /** Config-only view of one persisted channel entry — never claims a live adapter. */
  function channelConfigEntry(name: string, cfg: Record<string, unknown>) {
    return {
      display_name: typeof cfg.display_name === "string" ? cfg.display_name : name,
      available: false,
      loaded: false,
      install_hint: "No delivery adapter is implemented in this build",
      error: "",
      supports_test: false,
      sdk_available: false,
      fields: [],
      values: { enabled: cfg.enabled === true },
      secrets: {},
    };
  }

  router.get("/channels/config", (_req, res) => {
    res.json({
      config_path: "settings:channels",
      writable: true,
      runtime_running: false,
      channels: Object.fromEntries(
        Object.entries(channelState.channels).map(([name, cfg]) => [
          name,
          channelConfigEntry(name, cfg as Record<string, unknown>),
        ]),
      ),
    });
  });

  router.put("/channels/config/:name", (req, res) => {
    const name = String(req.params.name ?? "");
    const target = (channelState.channels as Record<string, unknown>)[name];
    if (!target || typeof target !== "object") {
      return res.status(404).json({ detail: "Unknown channel" });
    }
    const config = (req.body?.config ?? {}) as Record<string, unknown>;
    // Only the enabled flag is persistable in this build. Claiming "stored"
    // for a request that carried nothing persistable would be a lie, so
    // reject it instead of silently discarding the other keys.
    if (typeof config.enabled !== "boolean") {
      return res.status(400).json({
        detail:
          "config.enabled must be a boolean; only the enabled flag is stored in this build.",
      });
    }
    (target as Record<string, unknown>).enabled = config.enabled;
    persistChannelSettings();
    res.json({
      channel: channelConfigEntry(name, target as Record<string, unknown>),
      applied: "stored",
    });
  });

  // --- Live Runtime & Mandates ---

  let lastLiveBrokers: Array<Record<string, unknown>> = [];
  let lastLiveBrokersAt = 0;
  const LIVE_BROKERS_CACHE_TTL_MS = 60_000;

  router.get(
    "/live/status",
    asyncHandler(async (_req, res) => {
      if (liveRuntimeState.brokers.length > 0) {
        res.json(liveRuntimeState);
        return;
      }
      const gw = await gatewayHealth(4_000).catch(() => null);
      const liveBrokers = (gw?.brokers ?? [])
        .filter((b) => String(b.name ?? "") !== "yahoo")
        .map((b) => {
          const name = String(b.name ?? "broker");
          const available = Boolean(b.available);
          const caps = b.health && typeof b.health === "object"
            ? Object.entries(b.health as Record<string, Record<string, unknown>>)
                .filter(([, v]) => Boolean(v?.available))
                .map(([k]) => k)
            : [];
          return {
            broker: name,
            connector: {
              broker: name,
              oauth_token_present: available,
              is_live_broker: available,
              profile_id: `${name}_live`,
              transport: "tradex_gateway",
              connection_state: available ? "connected" : "disconnected",
              configured: true,
              sdk_installed: true,
              capabilities: caps,
            },
            mandate: null,
            runner: {
              broker: name,
              alive: available && gw?.feed?.broker === name,
              last_tick: null,
              last_tick_age_seconds: null,
            },
            halted: liveRuntimeState.global_halted,
          };
        });
      if (liveBrokers.length > 0) {
        lastLiveBrokers = liveBrokers;
        lastLiveBrokersAt = Date.now();
      }
      const resolvedBrokers =
        liveBrokers.length > 0
          ? liveBrokers
          : Date.now() - lastLiveBrokersAt <= LIVE_BROKERS_CACHE_TTL_MS
            ? lastLiveBrokers
            : [];
      res.json({
        global_halted: liveRuntimeState.global_halted,
        brokers: resolvedBrokers,
      });
    }),
  );

  // No /live/halt or /live/resume: their frontend wrappers were removed
  // with the live-runner UI, leaving endpoints that mutated a flag nobody
  // could set. global_halted remains readable (always false) on status.

  return router;
}
