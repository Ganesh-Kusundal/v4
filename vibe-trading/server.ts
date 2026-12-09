import "dotenv/config";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import express from "express";
import { createServer as createViteServer } from "vite";
import { createBackendApp } from "./backend/app.ts";
import { assertBindAllowed } from "./backend/services/config.ts";
import { ensureSeededRuns } from "./backend/services/backtestData.ts";
import { attachWsTickRelay } from "./backend/services/wsTickRelay.ts";
import { hydrateSessionsFromCore, hydrateSwarmRunsFromCore } from "./backend/services/geminiAgent.ts";
import { hydrateSettingsFromCore } from "./backend/services/settingsPersistence.ts";
import { hydrateResearchFromCore } from "./backend/services/researchPersistence.ts";
import { hydratePaperAccountsFromCore } from "./backend/services/paperPersistence.ts";
import { hydratePixelOfficeFromCore } from "./backend/services/pixelPersistence.ts";
import { hydratePortfolioStateFromCore } from "./backend/services/portfolioPersistence.ts";

const PORT = Number(process.env.PORT) || 3000;
const distDir = path.resolve(import.meta.dirname, "dist");
const isProd =
  process.env.NODE_ENV === "production" ||
  (fs.existsSync(path.join(distDir, "index.html")) && process.argv.includes("--prod"));

async function start() {
  // Fail fast: non-loopback HOST without BFF_TOKEN would expose the
  // unauthenticated BFF to the LAN. Loopback-only runs warn loudly in
  // assertBindAllowed. Auth wiring itself lives in backend/app.ts.
  const host = process.env.HOST || "127.0.0.1";
  assertBindAllowed(host);
  await ensureSeededRuns();
  // Spec 0007 P3: the in-memory session map is a cache over the core entity
  // store; hydrate it before serving so a restart loses nothing.
  const hydrated = await hydrateSessionsFromCore();
  if (hydrated > 0) console.log(`[agent] hydrated ${hydrated} session(s) from core`);
  const hydratedSettings = await hydrateSettingsFromCore();
  if (hydratedSettings > 0) console.log(`[settings] hydrated ${hydratedSettings} famil(ies) from core`);
  const hydratedResearch = await hydrateResearchFromCore();
  if (hydratedResearch > 0) console.log(`[research] hydrated ${hydratedResearch} record(s) from core`);
  const hydratedPaper = await hydratePaperAccountsFromCore();
  if (hydratedPaper > 0) console.log(`[paper] hydrated ${hydratedPaper} account(s) from core`);
  const hydratedPixel = await hydratePixelOfficeFromCore();
  if (hydratedPixel > 0) console.log(`[pixel-office] hydrated ${hydratedPixel} record(s) from core`);
  const hydratedPortfolio = await hydratePortfolioStateFromCore();
  if (hydratedPortfolio > 0) console.log(`[portfolio] hydrated ${hydratedPortfolio} record(s) from core`);
  const hydratedSwarm = await hydrateSwarmRunsFromCore();
  if (hydratedSwarm > 0) console.log(`[swarm] hydrated ${hydratedSwarm} run(s) from core`);

  const app = createBackendApp();

  if (isProd) {
    app.use(express.static(distDir));
    app.get("*", (_req, res) => {
      res.sendFile(path.join(distDir, "index.html"));
    });
  } else {
    const vite = await createViteServer({
      server: { middlewareMode: true },
      appType: "spa",
    });
    app.use(vite.middlewares);
  }

  const httpServer = http.createServer(app);
  attachWsTickRelay(httpServer);

  httpServer.listen(PORT, host, () => {
    console.log(`Vibe-Trading running on http://${host}:${PORT}`);
  });
}

start().catch((err) => {
  console.error("Failed to start Vibe-Trading server:", err);
  process.exit(1);
});
