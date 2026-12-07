import crypto from "node:crypto";
import { Router } from "express";
import {
  advancePaperAccount,
  paperAccounts,
  portfolioState,
} from "../services/state.ts";
import { getBrokerPortfolio } from "../services/portfolio.ts";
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

  router.post("/api/portfolio/imports/extraetf", (_req, res) => {
    res.json({ status: "ok", import: { id: `imp_${crypto.randomBytes(4).toString("hex")}` } });
  });

  router.get("/api/connections", (_req, res) => {
    res.json({
      status: "ok",
      connections: portfolioState.connections,
      profiles: portfolioState.profiles,
      plugin_directory: "~/.vibe-trading/plugins",
    });
  });

  router.post("/api/connections", (req, res) => {
    const profile =
      portfolioState.profiles.find((p) => p.id === req.body?.profile_id) ??
      portfolioState.profiles[0];
    const conn = {
      portfolio_eligible: true,
      id: String(req.body?.id || `conn_${crypto.randomBytes(4).toString("hex")}`),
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
      credential_status: {},
      credentials_configured: true,
      portfolio_compatibility: profile.portfolio_compatibility,
    };
    portfolioState.connections.push(conn);
    res.json({ status: "ok", connection: conn });
  });

  router.post("/api/connections/:id/credentials", (_req, res) => {
    res.json({ status: "ok", credential_status: { api_key: true } });
  });

  router.put("/api/connections/:id/endpoint", (_req, res) => {
    res.json({ status: "ok" });
  });

  router.post("/api/connections/:id/check", (req, res) => {
    res.json({ status: "ok", connection_id: req.params.id, report: { ok: true, latency_ms: 42 } });
  });

  router.get("/api/connections/:id/accounts", (req, res) => {
    res.json({
      status: "ok",
      connection_id: req.params.id,
      account_ref: "PA-849201",
      accounts: [
        {
          account_ref: "PA-849201",
          label: "Primary Paper Account",
          is_default: true,
          agentic_allowed: true,
          deactivated: false,
        },
      ],
    });
  });

  router.put("/api/connections/:id/account", (req, res) => {
    const c =
      portfolioState.connections.find((x) => x.id === req.params.id) ??
      portfolioState.connections[0];
    if (req.body?.account_ref) c.account_ref = req.body.account_ref;
    res.json({ status: "ok", connection: c });
  });

  router.delete("/api/connections/:id", (req, res) => {
    const idx = portfolioState.connections.findIndex((x) => x.id === req.params.id);
    if (idx >= 0) portfolioState.connections.splice(idx, 1);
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
    const { history: _h, ...out } = acct;
    res.json(out);
  });

  router.post(
    "/api/paper-accounts/:id/advance",
    asyncHandler(async (req, res) => {
      const out = await advancePaperAccount(req.params.id, req.body ?? {});
      if (!out) return res.status(404).json({ detail: "Paper account not found" });
      const { history: _h, ...acct } = out.account;
      res.json({ account: acct, result: out.result, committed: out.committed });
    }),
  );

  router.get("/api/paper-accounts/:id/history", (req, res) => {
    const acct = paperAccounts.find((a) => a.id === req.params.id);
    res.json(acct?.history ?? []);
  });

  // --- Shannon Portfolio Risk Diagnosis ---

  router.get("/api/shannon/status", (_req, res) => res.json({ configured: true }));

  router.get("/api/shannon/catalog", (_req, res) => {
    res.json({
      data: {
        universes: [
          { id: "csi300", ready: true, current_as_of: "2026-11-20" },
          { id: "csi500", ready: true, current_as_of: "2026-11-20" },
        ],
      },
    });
  });

  router.post("/api/shannon/diagnosis", (req, res) => {
    const holdings = Array.isArray(req.body?.holdings) ? req.body.holdings : [];
    const equalW = holdings.length ? 1 / holdings.length : 0;
    res.json({
      status: "ok",
      requested_date: String(req.body?.date ?? "2026-11-20"),
      weight_assumption: holdings.every((h: { weight?: number }) => typeof h.weight === "number")
        ? "custom"
        : "equal",
      data: {
        exposures: {
          portfolio: {
            BETA: 0.24,
            VALUE: 0.41,
            GROWTH: 0.18,
            QUALITY: 0.62,
            MOMENTUM_12M: 0.35,
            MOMENTUM_6M: 0.29,
            VOLATILITY: -0.15,
            LIQUIDITY: 0.22,
            SIZE: 0.54,
            LEVERAGE: -0.18,
          },
        },
        holdings: holdings.map((h: { code: string; weight?: number }) => ({
          ts_code: h.code,
          name: h.code,
          industry: "A-Share Equity",
          normalized_weight: h.weight ?? equalW,
          exposures: { BETA: 0.2, VALUE: 0.4, GROWTH: 0.2, QUALITY: 0.5 },
        })),
        missing: [],
        risk_attribution: {
          total_risk: 0.168,
          top_stock_contributions: Object.fromEntries(
            holdings
              .slice(0, 5)
              .map((h: { code: string }) => [
                h.code,
                Number((0.168 / Math.max(1, holdings.length)).toFixed(4)),
              ]),
          ),
        },
      },
      meta: {
        as_of: "2026-11-20",
        requested_holding_count: holdings.length,
        included_holding_count: holdings.length,
        excluded_holding_count: 0,
        risk_window_days: 252,
      },
      warnings: [],
    });
  });

  return router;
}
