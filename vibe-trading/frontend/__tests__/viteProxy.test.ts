import fs from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";

// W4F: the Node backend is deleted. Dev is plain Vite, which proxies every
// API/stream namespace to the Python core; production serving is the core's
// static mount. These tests pin that decision.
describe("Vite dev proxy to the Python core", () => {
  const root = path.resolve(__dirname, "../..");
  const config = fs.readFileSync(path.join(root, "vite.config.ts"), "utf8");
  const pkg = JSON.parse(fs.readFileSync(path.join(root, "package.json"), "utf8")) as {
    scripts: Record<string, string>;
    dependencies: Record<string, string>;
    devDependencies: Record<string, string>;
  };

  it("proxies the one /api namespace to the core with ws enabled", () => {
    expect(config).toContain("127.0.0.1:8000");
    expect(config).toContain("ws: true");
    const proxy = config.slice(config.indexOf("proxy: {"), config.indexOf("build: {"));
    // One entry: every REST call and the stream live under /api.
    expect(proxy.match(/^\s+"[^"]+": \{$/gm)?.map((line) => line.trim())).toEqual(['"/api": {']);
  });

  it("dev script is plain vite (no Node server)", () => {
    expect(pkg.scripts.dev).toBe("vite");
    expect(pkg.scripts.start).toBeUndefined();
    expect(pkg.scripts["test:backend"]).toBeUndefined();
  });

  it("no express/multer/ws/genai backend dependencies remain", () => {
    for (const dep of ["express", "multer", "ws", "@google/genai", "dotenv"]) {
      expect(pkg.dependencies[dep]).toBeUndefined();
    }
    for (const dep of ["@types/express", "@types/ws", "tsx"]) {
      expect(pkg.devDependencies[dep]).toBeUndefined();
    }
    // zod stays: openui widgets and shared/schemas use it.
    expect(pkg.dependencies.zod).toBeDefined();
    // The client generator stays, pinned in the script: it cannot be a
    // devDependency because it requires TypeScript 5 and this project is on 7.
    expect(pkg.scripts["gen:api"]).toContain("openapi-typescript@7.13.0");
  });

  it("the Node server and backend tree are gone", () => {
    expect(fs.existsSync(path.join(root, "server.ts"))).toBe(false);
    expect(fs.existsSync(path.join(root, "backend"))).toBe(false);
  });
});
