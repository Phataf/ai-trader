/// <reference types="vitest/config" />
import { fileURLToPath, URL } from "node:url";
import react from "@vitejs/plugin-react";
import { defineConfig, type Plugin } from "vite";

/**
 * Content Security Policy injected into the production build only (the dev server needs inline styles for HMR).
 * Scripts come from the same origin only; no third-party host is ever contacted (no CDN, no telemetry).
 * `style-src 'unsafe-inline'` is required by the chart library, which sets style attributes on its canvas layers.
 * `frame-ancestors` cannot be set by a meta tag: the API (milestone 4.2) sends it as a header.
 */
const CSP = [
  "default-src 'self'",
  "script-src 'self'",
  "style-src 'self' 'unsafe-inline'",
  "font-src 'self'",
  "img-src 'self' data:",
  "connect-src 'self'",
  "worker-src 'self'",
  "manifest-src 'self'",
  "object-src 'none'",
  "base-uri 'none'",
  "form-action 'none'",
].join("; ");

/** Read API of milestone 4.2, loopback only. The Host header is kept (127.0.0.1), as the API checks it. */
const API_PROXY = { target: "http://127.0.0.1:8765", changeOrigin: false, secure: false, ws: false } as const;

function contentSecurityPolicy(): Plugin {
  return {
    name: "traderia-csp",
    apply: "build",
    transformIndexHtml: (html) =>
      html.replace("<!-- csp -->", `<meta http-equiv="Content-Security-Policy" content="${CSP}" />`),
  };
}

/**
 * `--mode operational` (milestone 4.2) builds the operational interface: it reads the local API only and contains no
 * fixture (`src/data/mode.ts`). Any other mode builds the marked mock-ups. Set here rather than in an `.env.*` file,
 * which the repository ignores (secrets protection).
 */
export default defineConfig(({ mode }) => ({
  define: mode === "operational" ? { "import.meta.env.VITE_DATA_MODE": JSON.stringify("operational") } : {},
  plugins: [react(), contentSecurityPolicy()],
  resolve: { alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) } },
  // Local only: never exposed beyond this computer before passkeys and the VPN (ADR 0015).
  // `/api` is relayed to the read API on the loopback address (`traderia api serve`): same origin, no CORS.
  server: { host: "127.0.0.1", port: 5173, strictPort: true, proxy: { "/api": API_PROXY } },
  preview: { host: "127.0.0.1", port: 4173, strictPort: true, proxy: { "/api": API_PROXY } },
  build: { target: "es2023", sourcemap: false, chunkSizeWarningLimit: 400 },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/test/setup.ts"],
    css: false,
    restoreMocks: true,
  },
}));
