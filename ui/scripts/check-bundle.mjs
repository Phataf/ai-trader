#!/usr/bin/env node
/**
 * Post-build checks of the UI bundle (run by `npm run check`, proposed as the UI CI job):
 * - size budgets in gzip bytes (initial entry, each lazy chunk, all JavaScript);
 * - no source map shipped;
 * - the Content Security Policy is present in index.html;
 * - no external host other than an allowlist of inert strings (SVG namespaces, the chart library attribution
 *   link, React error documentation, the router fallback origin). None of them is ever fetched: the CSP's
 *   `connect-src 'self'` would block it anyway.
 */
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative } from "node:path";
import { fileURLToPath } from "node:url";
import { gzipSync } from "node:zlib";

const DIST = fileURLToPath(new URL("../dist", import.meta.url));
const KB = 1024;
const BUDGET = {
  entryGzip: 180 * KB,
  chunkGzip: 70 * KB,
  totalJsGzip: 420 * KB,
  cssGzip: 20 * KB,
};
const ALLOWED_HOSTS = new Set([
  "http://www.w3.org", // SVG and XHTML namespaces
  "https://www.tradingview.com", // attribution link required by lightweight-charts (Apache-2.0 NOTICE)
  "https://react.dev", // React production error decoder URLs, never fetched
  "http://localhost", // TanStack Router fallback origin when window.origin is "null"
]);

function walk(dir) {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    return statSync(path).isDirectory() ? walk(path) : [path];
  });
}

const files = walk(DIST);
const errors = [];
const gz = (path) => gzipSync(readFileSync(path)).length;
const fmt = (bytes) => `${(bytes / KB).toFixed(1)} kB`;

const indexHtml = readFileSync(join(DIST, "index.html"), "utf8");
const entryMatch = indexHtml.match(/<script type="module"[^>]*src="\/(assets\/[^"]+\.js)"/);
if (!entryMatch?.[1]) errors.push("index.html: module entry script not found");
if (!indexHtml.includes('http-equiv="Content-Security-Policy"')) errors.push("index.html: CSP meta missing");

const js = files.filter((f) => f.endsWith(".js") && f.includes("assets"));
const css = files.filter((f) => f.endsWith(".css"));
let totalJs = 0;
for (const file of js) {
  const size = gz(file);
  totalJs += size;
  const rel = relative(DIST, file).replaceAll("\\", "/");
  const isEntry = entryMatch?.[1] === rel;
  const limit = isEntry ? BUDGET.entryGzip : BUDGET.chunkGzip;
  if (size > limit) errors.push(`${rel}: ${fmt(size)} gzip exceeds ${fmt(limit)}`);
  if (isEntry) console.log(`entry ${rel}: ${fmt(size)} gzip (budget ${fmt(limit)})`);
}
console.log(`all JavaScript: ${fmt(totalJs)} gzip in ${js.length} files (budget ${fmt(BUDGET.totalJsGzip)})`);
if (totalJs > BUDGET.totalJsGzip)
  errors.push(`total JavaScript ${fmt(totalJs)} gzip exceeds ${fmt(BUDGET.totalJsGzip)}`);

const totalCss = css.reduce((sum, f) => sum + gz(f), 0);
console.log(`all CSS: ${fmt(totalCss)} gzip (budget ${fmt(BUDGET.cssGzip)})`);
if (totalCss > BUDGET.cssGzip) errors.push(`total CSS ${fmt(totalCss)} gzip exceeds ${fmt(BUDGET.cssGzip)}`);

for (const file of files) {
  const rel = relative(DIST, file).replaceAll("\\", "/");
  if (file.endsWith(".map")) errors.push(`${rel}: source map shipped`);
  if (!/\.(js|css|html|webmanifest|svg)$/.test(file)) continue;
  const text = readFileSync(file, "utf8");
  for (const [host] of text.matchAll(/https?:\/\/[a-zA-Z0-9.-]+/g)) {
    if (!ALLOWED_HOSTS.has(host)) errors.push(`${rel}: external host ${host}`);
  }
}

if (errors.length > 0) {
  console.error(`check-bundle: ${errors.length} problem(s)`);
  for (const e of errors) console.error(`  - ${e}`);
  process.exit(1);
}
console.log("check-bundle: ok");
