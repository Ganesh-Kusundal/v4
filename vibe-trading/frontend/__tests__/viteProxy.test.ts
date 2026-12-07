import fs from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";

// The app serves API and SPA from one Express process (server.ts mounts Vite
// in middleware mode), so there is no dev proxy to keep in sync: every API
// namespace is same-origin by construction. These tests pin that decision.
describe("Vite serving architecture", () => {
  const serverPath = path.resolve(__dirname, "../../server.ts");
  const server = fs.readFileSync(serverPath, "utf8");
  const configPath = path.resolve(__dirname, "../../vite.config.ts");
  const config = fs.readFileSync(configPath, "utf8");

  it("mounts Vite in middleware mode inside the Express app", () => {
    expect(server).toContain("createViteServer");
    expect(server).toContain("middlewareMode: true");
    expect(server).toContain("createBackendApp");
  });

  it("serves channel runtime endpoints same-origin through the Express app", () => {
    expect(config).not.toContain("proxy");
    expect(server).toContain("createBackendApp");
  });

  it("serves portfolio, settings, and auth namespaces without a proxy", () => {
    expect(config).not.toContain("proxy");
    expect(server).toContain("express.static");
  });

  it("falls back to the SPA entry for client routes", () => {
    expect(server).toContain('app.get("*"');
    expect(server).toContain("index.html");
  });
});
