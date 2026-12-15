import react from "@vitejs/plugin-react";
import fs from "fs";
import path from "path";
import { defineConfig } from "vite";

export default defineConfig(() => {
  return {
    plugins: [
      react(),
      // Copies frontend/assets into dist/ so root-relative URLs still resolve in production builds.
      {
        name: "copy-unbundled-frontend-assets",
        apply: "build",
        closeBundle(error?: Error): void {
          if (error) return;
          const distDir = path.resolve(import.meta.dirname, "dist");
          const frontendAssets = path.resolve(import.meta.dirname, "frontend/assets");
          const distAssets = path.resolve(distDir, "frontend/assets");
          if (fs.existsSync(distDir) && fs.existsSync(frontendAssets)) {
            fs.cpSync(frontendAssets, distAssets, { recursive: true, force: true });
          }
        },
      },
    ],
    resolve: {
      alias: {
        "@": path.resolve(import.meta.dirname, "./frontend"),
      },
    },
    server: {
      // I4: dev server binds loopback only. 0.0.0.0 + allowedHosts:true
      // exposed the standalone dev server to the LAN. Production serving
      // is the Python core (fastapi_app.mount_ui_static serves dist/);
      // host exposure here is an explicit opt-in via VITE_DEV_HOST (e.g. a
      // container dev shell), never the default.
      host: process.env.VITE_DEV_HOST || "127.0.0.1",
      port: 3000,
      allowedHosts:
        process.env.VITE_DEV_HOST
          ? true
          : ["localhost", "127.0.0.1", "[::1]"],
      hmr: process.env.DISABLE_HMR !== "true",
      watch: process.env.DISABLE_HMR === "true" ? null : {},
      // W4F T2: the dev loop is Vite alone; every API/stream namespace is
      // proxied to the Python core (ws:true for the stream socket).
      proxy: Object.fromEntries(
        [
          ["/api", false],
          ["/v1", false],
          ["/ws", true],
          ["/stream", true],
          ["/health", false],
          ["/metrics", false],
          ["/desk", false],
          // API paths only: /options and /portfolio themselves are pages of the app.
          ["^/options/", false],
          ["^/portfolio/", false],
          ["/positions", false],
          ["/holdings", false],
          ["/safety", false],
          ["/account", false],
          ["/quotes", false],
          ["/option-chain", false],
          // Only the status call: /runs/:runId itself is a page of the app.
          ["^/runs/[^/]+/status$", false],
        ].map(([prefix, ws]) => [
          prefix,
          { target: process.env.VITE_CORE_URL || "http://127.0.0.1:8000", ws, changeOrigin: true },
        ]),
      ),
    },
    build: {
      rollupOptions: {
        output: {
          manualChunks: (id: string) => {
            if (/node_modules\/(react|react-dom|react-router)\//.test(id)) return "vendor-react";
            if (/node_modules\/echarts\//.test(id)) return "vendor-charts";
            return undefined;
          },
        },
      },
    },
  };
});
