/// <reference types="vitest" />
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { resolve } from "path";

// Builds the SPA bundle into ../site/assent/ so Caddy can serve it from /assent/*.
// The app is served under /assent, and the verify route mirrors at /verify/*.
export default defineConfig({
  plugins: [react()],
  base: "/assent/",
  build: {
    outDir: resolve(__dirname, "../site/assent"),
    emptyOutDir: true,
    assetsDir: "assets",
    sourcemap: true,
    rollupOptions: {
      output: {
        // Vendor chunking: keep rarely-changing libraries in their own files
        // so browsers can cache them across app-code deploys. PDF libs are
        // split out separately because they only load inside the Sign route.
        manualChunks: {
          react: ["react", "react-dom", "react-router-dom"],
          pdf: ["pdf-lib", "pdfjs-dist"],
          qr: ["qrcode"],
        },
      },
    },
  },
  server: {
    port: 5173,
    proxy: {
      "/v1": {
        // The browser test points this at its own throwaway Etch server.
        target: process.env.ETCH_API_PROXY ?? "http://localhost:8100",
        changeOrigin: true,
      },
    },
  },
  preview: {
    // The browser test sets this to the production header from deploy/Caddyfile.assent.
    headers: process.env.ASSENT_CSP ? { "Content-Security-Policy": process.env.ASSENT_CSP } : {},
  },
  worker: {
    format: "es",
  },
  test: {
    environment: "node",
    include: ["src/**/*.test.ts", "src/**/*.test.tsx"],
  },
});
