import react from "@vitejs/plugin-react";
import fs from "fs";
import path from "path";
import { defineConfig } from "vite";

export default defineConfig(() => {
  const ui = {
    // I4: loopback only. 0.0.0.0 + allowedHosts:true exposed the UI server to
    // the LAN; host exposure is an explicit opt-in via VITE_DEV_HOST (e.g. a
    // container dev shell), never the default.
    host: process.env.VITE_DEV_HOST || "127.0.0.1",
    port: 3090,
    strictPort: true,
    allowedHosts: process.env.VITE_DEV_HOST ? (true as const) : ["localhost", "127.0.0.1", "[::1]"],
    // The API serves everything the UI calls under one namespace, so one
    // entry proxies it (ws for /api/stream) and no API path can collide with
    // a page route.
    proxy: {
      "/api": {
        target: process.env.VITE_CORE_URL || "http://127.0.0.1:8000",
        ws: true,
        changeOrigin: true,
      },
    },
  };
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
    // The UI is its own server on 3090 in both modes: `vite` (dev) and
    // `vite preview` (built dist/). The API is a separate server (8000) that
    // serves no pages; VITE_CORE_URL is the one place its address is set.
    server: { ...ui, hmr: process.env.DISABLE_HMR !== "true", watch: process.env.DISABLE_HMR === "true" ? null : {} },
    preview: ui,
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
