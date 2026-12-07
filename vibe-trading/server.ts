import "dotenv/config";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import express from "express";
import { createServer as createViteServer } from "vite";
import { createBackendApp } from "./backend/app.ts";
import { ensureSeededRuns } from "./backend/services/backtestData.ts";
import { attachWsTickRelay } from "./backend/services/wsTickRelay.ts";

const PORT = Number(process.env.PORT) || 3000;
const distDir = path.resolve(import.meta.dirname, "dist");
const isProd =
  process.env.NODE_ENV === "production" ||
  (fs.existsSync(path.join(distDir, "index.html")) && process.argv.includes("--prod"));

async function start() {
  await ensureSeededRuns();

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

  const host = process.env.HOST || "127.0.0.1";
  httpServer.listen(PORT, host, () => {
    console.log(`Vibe-Trading running on http://${host}:${PORT}`);
  });
}

start().catch((err) => {
  console.error("Failed to start Vibe-Trading server:", err);
  process.exit(1);
});
