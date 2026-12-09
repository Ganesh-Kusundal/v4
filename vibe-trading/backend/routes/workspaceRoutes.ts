import crypto from "node:crypto";
import { Router } from "express";
import { GoogleGenAI } from "@google/genai";
import { ensureSeededRuns } from "../services/backtestData.ts";
import { coreHealthReady } from "../services/coreClient.ts";
import { gatewayHealth } from "../services/gateway.ts";
import { callOpenRouterCompletion, fetchOpenRouterModels, isConfiguredApiKey } from "../services/openrouter.ts";
import {
  channelState,
  createResearchLabJob,
  customProviders,
  getResearchLabCatalog,
  labJobs,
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
import { confirmOrderProposal } from "../services/orderProposals.ts";
import { asyncHandler } from "../utils/http.ts";
import {
  persistChannelSettings,
  persistCustomProviders,
  persistLlmSettings,
  persistProviderKeys,
} from "../services/settingsPersistence.ts";
import {
  persistLabJob,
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
      const [gateway, core] = await Promise.all([
        gatewayHealth(1500),
        coreHealthReady(1500),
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
      evidence_missing: false,
      verification_status: String(req.body?.verification_status ?? "verified"),
      completeness: String(req.body?.completeness ?? "complete"),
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

  router.get("/api/research-artifacts/:artifactId/compare", (req, res) => {
    const from =
      researchArtifacts.find((a) => a.revision_id === req.query.from_revision_id) ??
      researchArtifacts[0];
    const to =
      researchArtifacts.find((a) => a.revision_id === req.query.to_revision_id) ??
      researchArtifacts[0];
    res.json({
      comparison: {
        artifact_id: req.params.artifactId,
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
          from_line_count: from.content.split("\n").length,
          to_line_count: to.content.split("\n").length,
          from_newline_style: "lf",
          to_newline_style: "lf",
          diff: to.content.split("\n").map((l) => `+ ${l}`),
          truncated: false,
        },
        evidence: {
          added: [],
          removed: [],
          unchanged_count: to.evidence.length,
          order_changed: false,
          changed: false,
        },
        metadata: {},
      },
    });
  });

  router.get("/api/research-artifacts/:artifactId/export", (req, res) => {
    const revs = researchArtifacts.filter((a) => a.artifact_id === req.params.artifactId);
    const latest = revs[revs.length - 1];
    if (!latest) return res.status(404).json({ detail: "Artifact not found" });
    const fmt = req.query.format === "markdown" ? "markdown" : "json";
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

  // --- Research Lab ---

  router.get(
    "/api/research-lab/catalog",
    asyncHandler(async (_req, res) => {
      await ensureSeededRuns();
      res.json(getResearchLabCatalog());
    }),
  );

  router.post("/api/research-lab/jobs", (req, res) => {
    const action = req.body?.action ?? "cost_sensitivity";
    const job = createResearchLabJob(action, req.body?.request ?? {});
    persistLabJob(job);
    res.json(job);
  });

  router.get("/api/research-lab/jobs/:id", (req, res) => {
    const job = labJobs.get(req.params.id);
    if (!job) return res.status(404).json({ detail: "Lab job not found" });
    res.json(job);
  });

  router.get("/api/research-lab/jobs/:id/report", (_req, res) => {
    res.setHeader("Content-Type", "text/csv");
    res.send(
      "date,oos_equity\n2026-01-02,1.0000\n2026-04-01,1.0640\n2026-07-01,1.1193\n2026-10-01,1.1036\n2026-11-20,1.1890\n",
    );
  });

  // --- Scheduled Runs ---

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
      next_run_at: Math.floor(Date.now() / 1000) + 3600,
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

  router.post("/scheduled-runs/proposals/:id/commit", (req, res) => {
    res.json({
      type: "scheduled_research.proposal",
      proposal_id: req.params.id,
      operation: "create",
      status: "committed",
      expires_at: Date.now() / 1000 + 3600,
    });
  });

  router.post("/scheduled-runs/proposals/:id/discard", (req, res) => {
    res.json({
      type: "scheduled_research.proposal",
      proposal_id: req.params.id,
      operation: "create",
      status: "discarded",
      expires_at: Date.now() / 1000 + 3600,
    });
  });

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

      return res.json({
        provider: "gemini",
        models: ["gemini-4-hydrogen", "gemini-3.1-flash-lite"],
        free_models: [],
        source: "default",
        effort_levels: {
          "gemini-4-hydrogen": ["low", "medium", "high"],
          "gemini-3.1-flash-lite": ["low", "medium", "high"],
        },
        default_effort_levels: {
          "gemini-4-hydrogen": "medium",
          "gemini-3.1-flash-lite": "medium",
        },
        model_labels: {
          "gemini-4-hydrogen": "Gemini 4 Hydrogen",
          "gemini-3.1-flash-lite": "Gemini 3.1 Flash Lite",
        },
      });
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

  router.get("/settings/custom-providers", (_req, res) => {
    res.json({ status: "ok", providers: customProviders });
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
      const bodyText = (await resp.text().catch(() => "")).slice(0, 200);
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
    const p = {
      id: req.body?.id || `prov_${crypto.randomBytes(4).toString("hex")}`,
      label: req.body?.label || "Custom",
      base_url: req.body?.base_url || "",
      model: req.body?.model || "",
      api_key_configured: true,
      active: false,
    };
    customProviders.push(p);
    persistCustomProviders();
    res.json({ status: "ok", provider: p });
  });

  router.post("/settings/custom-providers/:id/activate", (req, res) => {
    res.json({
      status: "ok",
      active_id: req.params.id,
      model: llmSettingsState.model_name,
      base_url: llmSettingsState.base_url,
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
    if (typeof config.enabled === "boolean") {
      (target as Record<string, unknown>).enabled = config.enabled;
      persistChannelSettings();
    }
    res.json({
      channel: channelConfigEntry(name, target as Record<string, unknown>),
      applied: "stored",
    });
  });

  // --- Live Runtime & Mandates ---

  router.get("/live/status", (_req, res) => res.json(liveRuntimeState));

  router.post("/live/halt", (req, res) => {
    liveRuntimeState.global_halted = true;
    for (const b of liveRuntimeState.brokers) {
      b.halted = true;
      b.runner.alive = false;
    }
    res.json({
      halted: true,
      broker: req.body?.broker ?? null,
      reason: req.body?.reason ?? "User halted",
      sentinel: "HALTED",
    });
  });

  router.post("/live/resume", (req, res) => {
    liveRuntimeState.global_halted = false;
    for (const b of liveRuntimeState.brokers) b.halted = false;
    res.json({
      halted: false,
      broker: req.body?.broker ?? null,
      reason: "Resumed",
      sentinel: "ACTIVE",
    });
  });

  return router;
}
