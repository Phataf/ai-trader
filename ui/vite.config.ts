/// <reference types="vitest/config" />
import { existsSync, readFileSync } from "node:fs";
import { resolve } from "node:path";
import { fileURLToPath, URL } from "node:url";
import react from "@vitejs/plugin-react";
import { defineConfig, type Plugin } from "vite";
import { type ApiTarget, apiTarget, assertBuiltFor } from "./src/data/apiTarget";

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

/**
 * Read API, loopback only: `traderia api serve` on 8765 by default, `traderia api serve-sim` on 8766 when
 * `TRADERIA_UI_API_PORT` asks for it (`src/data/apiTarget.ts`). The Host header is kept (127.0.0.1), as the API
 * checks it.
 */
function apiProxy(target: ApiTarget) {
  return {
    "/api": { target: `http://127.0.0.1:${target.port}`, changeOrigin: false, secure: false, ws: false },
  };
}

/** Marks an operational build with the API it names, and refuses to preview it through the other one. */
function apiTargetMark(target: ApiTarget, operational: boolean): Plugin {
  const file = "api-target.txt";
  return {
    name: "traderia-api-target",
    generateBundle() {
      if (operational) this.emitFile({ type: "asset", fileName: file, source: target.kind });
    },
    configurePreviewServer(server) {
      const mark = resolve(server.config.root, server.config.build.outDir, file);
      assertBuiltFor(existsSync(mark) ? readFileSync(mark, "utf8") : undefined, target);
    },
  };
}

function contentSecurityPolicy(): Plugin {
  return {
    name: "traderia-csp",
    apply: "build",
    transformIndexHtml: (html) =>
      html.replace("<!-- csp -->", `<meta http-equiv="Content-Security-Policy" content="${CSP}" />`),
  };
}

/** A variable, not `import.meta.url` in place: under jsdom Vite rewrites that form to a web address. */
const CONFIG_URL = import.meta.url;

/**
 * `--mode operational` (milestone 4.2) builds the operational interface: it reads the local API only and contains no
 * fixture (`src/data/mode.ts`). Any other mode builds the marked mock-ups. Set here rather than in an `.env.*` file,
 * which the repository ignores (secrets protection).
 */
export default defineConfig(({ mode }) => {
  const operational = mode === "operational";
  const api = apiTarget(process.env.TRADERIA_UI_API_PORT);
  return {
    define: operational
      ? {
          "import.meta.env.VITE_DATA_MODE": JSON.stringify("operational"),
          "import.meta.env.VITE_API_TARGET": JSON.stringify(api.kind),
        }
      : {},
    plugins: [react(), contentSecurityPolicy(), apiTargetMark(api, operational)],
    resolve: { alias: { "@": fileURLToPath(new URL("./src", CONFIG_URL)) } },
    // Local only: never exposed beyond this computer before passkeys and the VPN (ADR 0015).
    // `/api` is relayed to the read API on the loopback address: same origin, no CORS.
    server: { host: "127.0.0.1", port: 5173, strictPort: true, proxy: apiProxy(api) },
    preview: { host: "127.0.0.1", port: 4173, strictPort: true, proxy: apiProxy(api) },
    build: { target: "es2023", sourcemap: false, chunkSizeWarningLimit: 400 },
    test: {
      environment: "jsdom",
      globals: true,
      setupFiles: ["./src/test/setup.ts"],
      css: false,
      restoreMocks: true,
    },
  };
});
