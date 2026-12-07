import express, { type Express, type NextFunction, type Request, type Response } from "express";
import { createAlphaRouter } from "./routes/alphaRoutes.ts";
import { createBacktestRouter } from "./routes/backtestRoutes.ts";
import { createIntradayRouter } from "./routes/intradayRoutes.ts";
import { createMarketRouter } from "./routes/marketRoutes.ts";
import { createOptionsRouter } from "./routes/optionsRoutes.ts";
import { createPortfolioRouter } from "./routes/portfolioRoutes.ts";
import { createSessionRouter } from "./routes/sessionRoutes.ts";
import { createWorkspaceRouter } from "./routes/workspaceRoutes.ts";
import {
  consumeSseTicket,
  getBffToken,
  hasValidBffToken,
  isLoopbackAddress,
} from "./services/config.ts";

/** SSE endpoints: EventSource cannot send headers, so a minted ticket suffices. */
const SSE_PATHS: Array<(path: string) => boolean> = [
  (p) => /^\/sessions\/[^/]+\/events$/.test(p),
  (p) => /^\/swarm\/runs\/[^/]+\/events$/.test(p),
  (p) => /^\/alpha\/(bench|compare)\/[^/]+\/stream$/.test(p),
];

function isSsePath(path: string): boolean {
  return SSE_PATHS.some((m) => m(path));
}

/**
 * BFF auth gate (Inc5 / X4).
 * - GET /api/health stays unauthenticated.
 * - Token configured: protected routes require Bearer/x-bff-token; SSE
 *   endpoints also accept a single-use `?ticket=` (consumed here so a
 *   replayed ticket cannot re-enter). Refusals are 401 `{detail}`.
 * - No token: protected routes require a loopback remote address (dev
 *   model); non-loopback remotes get 403. server.ts fail-fast covers the
 *   non-loopback bind case at startup.
 */
function bffAuthMiddleware(req: Request, res: Response, next: NextFunction): void {
  if (req.path === "/api/health") {
    next();
    return;
  }
  const token = getBffToken();
  if (token) {
    if (hasValidBffToken(req)) {
      next();
      return;
    }
    if (isSsePath(req.path)) {
      const ticket = typeof req.query.ticket === "string" ? req.query.ticket : undefined;
      if (ticket && consumeSseTicket(ticket)) {
        next();
        return;
      }
    }
    res.status(401).json({ detail: "Unauthorized: valid BFF token required" });
    return;
  }
  const remote = req.socket.remoteAddress ?? req.ip;
  if (isLoopbackAddress(remote)) {
    next();
    return;
  }
  res.status(403).json({ detail: "Forbidden: no BFF token configured; loopback only" });
}

/**
 * Constructs the modular Express backend API application.
 * Frontend asset serving (Vite dev middleware or static dist/) is attached by server.ts.
 */
export function createBackendApp(): Express {
  const app = express();
  app.use(express.json({ limit: "10mb" }));
  app.use(bffAuthMiddleware);

  // Mount domain-scoped API routers
  app.use(createWorkspaceRouter());
  app.use(createMarketRouter());
  app.use(createBacktestRouter());
  app.use(createIntradayRouter());
  app.use(createSessionRouter());
  app.use(createOptionsRouter());
  app.use(createAlphaRouter());
  app.use(createPortfolioRouter());

  // Structured JSON error handler for malformed payloads or unexpected backend errors
  app.use((err: unknown, _req: Request, res: Response, _next: NextFunction) => {
    const status =
      typeof err === "object" &&
      err !== null &&
      "status" in err &&
      typeof (err as { status: unknown }).status === "number"
        ? (err as { status: number }).status
        : 500;
    const message =
      status < 500 && err instanceof Error
        ? err.message
        : "An unexpected backend error occurred.";
    if (status >= 500) {
      console.error("[backend error]", err);
    }
    res.status(status).json({ detail: message });
  });

  return app;
}
