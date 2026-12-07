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
      host: "0.0.0.0",
      port: 3000,
      allowedHosts: true,
      hmr: process.env.DISABLE_HMR !== "true",
      watch: process.env.DISABLE_HMR === "true" ? null : {},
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
