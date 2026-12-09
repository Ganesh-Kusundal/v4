import crypto from "node:crypto";
import { Router } from "express";
import {
  advancePaperAccount,
  paperAccounts,
  portfolioState,
} from "../services/state.ts";
import { getBrokerPortfolio } from "../services/portfolio.ts";
import { persistPaperAccount } from "../services/paperPersistence.ts";
import { persistPortfolioState } from "../services/portfolioPersistence.ts";
import { gatewayHealth } from "../services/gateway.ts";
import { asyncHandler } from "../utils/http.ts";

export function createPortfolioRouter(): Router {
  const router = Router();

  // --- Portfolio & Connections ---

  // The snapshot is the user's real broker book mapped from the gateway
  // (services/portfolio.ts). It is never sample or seeded data: an unreachable
  // gateway yields one error account per configured broker with no rows.
  router.get(
    "/api/portfolio",
    asyncHandler(async (_req, res) => {
      const snapshot = await getBrokerPortfolio();
      res.json({ status: "ok", snapshot });
    }),
  );

  router.post(
    "/api/portfolio/refresh",
    asyncHandler(async (_req, res) => {
      const snapshot = await getBrokerPortfolio({ forceRefresh: true });
      res.json({ status: "ok", snapshot });
    }),
  );

  router.get("/api/portfolio/refresh-status", (_req, res) => {
    res.json({ status: "ok", refresh: { running: false, current: null, sources: {} } });
  });

  router.get(
    "/api/portfolio/analysis-context",
    asyncHandler(async (_req, res) => {
      const snapshot = await getBrokerPortfolio();
      res.json({
        status: "ok",
        context: {
          totals: snapshot.totals,
          position_count: snapshot.positions.length,
        },
      });
    }),
  );

  router.post("/api/portfolio/sources/:id/reconnect", (req, res) => {
    res.json({
      status: "ok",
      reconnect: {
        running: false,
        source_id: req.params.id,
        status: "authorized",
        error: null,
        started_at: new Date().toISOString(),
        finished_at: new Date().toISOString(),
      },
    });
  });

  router.get("/api/portfolio/reconnect-status", (_req, res) => {
    res.json({
      status: "ok",
      reconnect: {
        running: false,
        source_id: null,
        status: "idle",
        error: null,
        started_at: null,
        finished_at: null,
      },
    });
  });

  router.get("/api/portfolio/settings", (_req, res) => {
    res.json({
      status: "ok",
      settings: portfolioState.settings,
      catalog: portfolioState.connections.map((c) => ({
        source_kind: "connection",
        id: c.id,
        connection_id: c.id,
        profile_id: c.profile_id,
        connector: c.connector,
        label: c.label,
        environment: c.environment,
        transport: c.transport,
        capabilities: c.capabilities,
        readonly: c.readonly,
        notes: c.portfolio_compatibility.note,
        selected: portfolioState.settings.sources.some(
          (s) => s.connection_id === c.id && s.enabled,
        ),
        source_id: c.id,
        supports_reconnect: c.supports_reconnect,
        credential_fields: c.credential_fields,
        credential_status: c.credential_status,
        credentials_configured: c.credentials_configured,
        portfolio_compatibility: c.portfolio_compatibility,
      })),
    });
  });

  router.put("/api/portfolio/settings", (req, res) => {
    if (req.body?.display_currency) {
      portfolioState.settings.display_currency = req.body.display_currency;
    }
    if (Array.isArray(req.body?.sources)) {
      portfolioState.settings.sources = req.body.sources;
    }
    persistPortfolioState();
    res.json({ status: "ok", settings: portfolioState.settings, catalog: [] });
  });

  // Daily portfolio history was fabricated sample data; it is removed on
  // purpose. The page shows a calm empty state instead of a made-up line.
  router.get("/api/portfolio/history", (_req, res) => {
    res.json({ status: "ok", history: [] });
  });

  router.post(
    "/api/portfolio/rebalance",
    asyncHandler(async (req, res) => {
      const snapshot = await getBrokerPortfolio();
      const targetWeights = (req.body?.target_weights ?? {}) as Record<string, number>;
      const total = snapshot.totals.inr;
      // With no known portfolio total there is nothing to weight against, and
      // targets derived from a 0 baseline would be an invented number. The
      // proposal is simply empty in that case.
      const rows =
        total == null || total <= 0
          ? []
          : snapshot.positions
              .filter((p) => p.market_value != null)
              .map((p) => {
                const w = targetWeights[p.symbol] ?? (p.market_value ?? 0) / total;
                const targetVal = Number((total * w).toFixed(2));
                return {
                  canonical_id: p.symbol,
                  current_value: p.market_value ?? 0,
                  target_value: targetVal,
                  change_value: Number((targetVal - (p.market_value ?? 0)).toFixed(2)),
                };
              });
      res.json({
        status: "ok",
        proposal: {
          mode: "proposal_only",
          snapshot_id: snapshot.snapshot_id,
          currency: "INR",
          rows,
        },
      });
    }),
  );

  router.get(
    "/api/portfolio/export.csv",
    asyncHandler(async (_req, res) => {
      const snapshot = await getBrokerPortfolio();
      const header = "symbol,broker,kind,instrument,quantity,avg_price,ltp,market_value_inr,unrealized_pnl_inr\n";
      const cell = (v: number | string | null | undefined) => (v == null ? "" : String(v));
      const body = snapshot.positions
        .map(
          (p) =>
            `${p.symbol},${p.broker},${p.position_kind},${cell(p.instrument)},${p.quantity},${cell(p.cost_price)},${cell(p.market_price)},${cell(p.market_value)},${cell(p.unrealized_pnl)}`,
        )
        .join("\n");
      res.setHeader("Content-Type", "text/csv");
      res.send(header + body);
    }),
  );

  // No ExtraETF CSV import: the old endpoint discarded the uploaded CSV
  // and returned a fabricated import id. No CSV parser or positions store
  // for imported holdings exists in this build, so the route is absent
  // (404) and the UI import form was removed with it.

  router.get("/api/connections", (_req, res) => {
    res.json({
      status: "ok",
      connections: portfolioState.connections,
      profiles: portfolioState.profiles,
      plugin_directory: "~/.vibe-trading/plugins",
    });
  });

  router.post("/api/connections", (req, res) => {
    const profile = portfolioState.profiles.find((p) => p.id === req.body?.profile_id);
    if (!profile) {
      return res.status(404).json({ detail: "Unknown connection profile" });
    }
    const id = String(req.body?.id || `conn_${crypto.randomBytes(4).toString("hex")}`);
    const conn = {
      portfolio_eligible: true,
      id,
      profile_id: profile.id,
      label: String(req.body?.label || profile.label),
      account_ref: "DEFAULT",
      account_selection_required: false,
      connector: profile.connector,
      environment: profile.environment,
      transport: profile.transport,
      readonly: profile.readonly,
      capabilities: profile.capabilities,
      supports_reconnect: profile.supports_reconnect,
      credential_fields: profile.credential_fields,
      credential_status: {} as Record<string, boolean>,
      // Nothing has been stored yet: configured only when the profile
      // declares no credential fields at all.
      credentials_configured: profile.credential_fields.length === 0,
      portfolio_compatibility: profile.portfolio_compatibility,
      endpoint: null,
    };
    portfolioState.connections.push(conn);
    persistPortfolioState();
    res.json({ status: "ok", connection: conn });
  });

  // No credential-vault endpoint: the old handler returned
  // {api_key: true} while storing nothing, and no vault exists in this
  // build for connection secrets to be stored in. Absent (404), and the
  // ConnectionCenter credential inputs were removed with it.

  // Socket endpoint for local-plugin/sdks connections. Persisted on the
  // connection record so `GET /api/connections` reflects what was saved;
  // there is no live socket to probe here.
  router.put("/api/connections/:id/endpoint", (req, res) => {
    const conn = portfolioState.connections.find((x) => x.id === req.params.id);
    if (!conn) return res.status(404).json({ detail: "Connection not found" });
    const host = typeof req.body?.host === "string" ? req.body.host.trim() : "";
    const port = Number(req.body?.port);
    const valid =
      host.length > 0 &&
      host.length <= 253 &&
      !/[\s/\\@?#]/.test(host) &&
      Number.isInteger(port) &&
      port >= 1 &&
      port <= 65535;
    if (!valid) return res.status(400).json({ detail: "Invalid endpoint" });
    conn.endpoint = { host, port };
    persistPortfolioState();
    res.json({ status: "ok", connection: conn });
  });

  // A real probe, not a canned pass: `tradex_gateway` connections check the
  // gateway's own /v1/health; every other connector has no adapter in this
  // backend and reports that honestly.
  router.post(
    "/api/connections/:id/check",
    asyncHandler(async (req, res) => {
      const conn = portfolioState.connections.find((x) => x.id === req.params.id);
      if (!conn) return res.status(404).json({ detail: "Connection not found" });
      if (conn.connector !== "tradex_gateway") {
        return res.json({
          status: "ok",
          connection_id: req.params.id,
          report: {
            ok: false,
            status: "error",
            error: `no adapter implemented for connector "${conn.connector}"`,
          },
        });
      }
      const started = Date.now();
      const health = await gatewayHealth();
      const latency_ms = Date.now() - started;
      const ok = health.reachable && health.ready;
      res.json({
        status: "ok",
        connection_id: req.params.id,
        report: ok
          ? { ok: true, status: "ok", latency_ms }
          : {
              ok: false,
              status: "error",
              error: health.error ?? `gateway ${health.status}`,
              latency_ms,
            },
      });
    }),
  );

  // No connection in this backend can enumerate broker accounts — the gateway
  // portfolio is a different endpoint. Empty list, never a fabricated ref.
  router.get("/api/connections/:id/accounts", (req, res) => {
    const conn = portfolioState.connections.find((x) => x.id === req.params.id);
    if (!conn) return res.status(404).json({ detail: "Connection not found" });
    res.json({
      status: "ok",
      connection_id: req.params.id,
      account_ref: conn.account_ref ?? "",
      accounts: [],
    });
  });

  router.put("/api/connections/:id/account", (req, res) => {
    const c = portfolioState.connections.find((x) => x.id === req.params.id);
    if (!c) return res.status(404).json({ detail: "Connection not found" });
    if (typeof req.body?.account_ref !== "string" || !req.body.account_ref.trim()) {
      return res.status(400).json({ detail: "account_ref is required" });
    }
    c.account_ref = req.body.account_ref;
    persistPortfolioState();
    res.json({ status: "ok", connection: c });
  });

  router.delete("/api/connections/:id", (req, res) => {
    const idx = portfolioState.connections.findIndex((x) => x.id === req.params.id);
    if (idx >= 0) {
      portfolioState.connections.splice(idx, 1);
      persistPortfolioState();
    }
    res.json({ status: "ok", deleted: req.params.id });
  });

  // --- Paper Trading ---

  router.get("/api/paper-accounts", (_req, res) => {
    res.json(paperAccounts.map(({ history: _h, ...acct }) => acct));
  });

  router.post("/api/paper-accounts", (req, res) => {
    const id = `paper_${crypto.randomBytes(4).toString("hex")}`;
    const market = (req.body?.market ?? "us") as "cn_a" | "hk" | "us";
    const currency = market === "cn_a" ? "CNY" : market === "hk" ? "HKD" : "USD";
    const acct = {
      id,
      label: String(req.body?.label || "Paper Portfolio"),
      market,
      currency,
      start_on: String(req.body?.start || new Date().toISOString().slice(0, 10)),
      last_date: null,
      revision: 0,
      account_state: req.body?.account_state ?? { cash: 100000, positions: [] },
      last_result: null,
      history: [],
    };
    paperAccounts.push(acct);
    persistPaperAccount(acct);
    const { history: _h, ...out } = acct;
    res.json(out);
  });

  router.post(
    "/api/paper-accounts/:id/advance",
    asyncHandler(async (req, res) => {
      const out = await advancePaperAccount(req.params.id, req.body ?? {});
      if (!out) return res.status(404).json({ detail: "Paper account not found" });
      persistPaperAccount(out.account);
      const { history: _h, ...acct } = out.account;
      res.json({ account: acct, result: out.result, committed: out.committed });
    }),
  );

  router.get("/api/paper-accounts/:id/history", (req, res) => {
    const acct = paperAccounts.find((a) => a.id === req.params.id);
    res.json(acct?.history ?? []);
  });

  // --- Shannon Portfolio Risk Diagnosis ---
  // There is no Gildata/Shannon integration, so there is nothing honest to
  // serve: status answers "not configured" and the catalog/diagnosis routes
  // are removed outright — an unmatched path 404s instead of fabricating
  // universes or risk numbers.

  router.get("/api/shannon/status", (_req, res) => res.json({ configured: false }));

  return router;
}
