import express, { type Express, type NextFunction, type Request, type Response } from "express";
import { createAlphaRouter } from "./routes/alphaRoutes.ts";
import { createBacktestRouter } from "./routes/backtestRoutes.ts";
import { createIntradayRouter } from "./routes/intradayRoutes.ts";
import { createMarketRouter } from "./routes/marketRoutes.ts";
import { createOptionsRouter } from "./routes/optionsRoutes.ts";
import { createPortfolioRouter } from "./routes/portfolioRoutes.ts";
import { createSessionRouter } from "./routes/sessionRoutes.ts";
import { createWorkspaceRouter } from "./routes/workspaceRoutes.ts";

/**
 * Constructs the modular Express backend API application.
 * Frontend asset serving (Vite dev middleware or static dist/) is attached by server.ts.
 */
export function createBackendApp(): Express {
  const app = express();
  app.use(express.json({ limit: "10mb" }));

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
