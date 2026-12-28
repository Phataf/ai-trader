#!/usr/bin/env node
/**
 * Real-browser check of the interface, reproducible without installing anything: it drives the Chromium browser
 * already present on the machine (Microsoft Edge or Google Chrome, both preinstalled on GitHub-hosted runners) over
 * the DevTools protocol, with the WebSocket client built into Node 24.
 *
 * What it checks, on the production build served by `vite preview` on 127.0.0.1:
 * - axe-core in the real rendering engine, colour contrast included, on every route, in both themes, with both
 *   P&L palettes, at desktop and phone width (jsdom cannot compute contrast);
 * - no horizontal overflow at 375, 768, 1280 and 1440 px;
 * - keyboard: skip link first, a visible focus indicator on every tab stop, no focus trap, Ctrl+K palette opens,
 *   filters, navigates with Enter and closes with Escape;
 * - no console error and no CSP violation;
 * - optional captures (`--captures <dir>`) and a static gallery page, written outside the repository by default.
 *
 * With `--operational` (milestone 4.2), it checks the operational build (`dist-operational/`, no fixture) instead:
 * first with no API listening (every block « injoignable », never zero nor mock data), then against a stub API on
 * 127.0.0.1:8765 serving `scripts/api-sample.json` (SIMULATED responses validated against the real Pydantic
 * models by `tests/unit/test_api_app.py`): axe in both themes at 1440 and 375 px, overflow, priorities first,
 * no emergency command, keyboard, and « non disponible » on views without an operational source.
 *
 * Usage (from ui/):  npm run build && node scripts/browser-check.mjs [--captures [dir]] [--base http://127.0.0.1:4173]
 *                    npm run check:browser:operational
 * Exit code 1 when any check fails. Nothing leaves 127.0.0.1.
 */
import { spawn } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { homedir, tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { setTimeout as sleep } from "node:timers/promises";
import { fileURLToPath } from "node:url";

const UI = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const args = process.argv.slice(2);
const flag = (name) => args.includes(name);
const option = (name, fallback) => {
  const i = args.indexOf(name);
  return i >= 0 && args[i + 1] && !args[i + 1].startsWith("--") ? args[i + 1] : fallback;
};
const DEFAULT_CAPTURES = join(homedir(), "Downloads", "traderia-captures", "jalon-4.1");
const capturesDir = flag("--captures") ? resolve(option("--captures", DEFAULT_CAPTURES)) : null;
let base = option("--base", null);
const operational = flag("--operational");
const DIST = operational ? "dist-operational" : "dist";

const ROUTES = [
  { path: "/", name: "01-vue-ensemble", title: "Vue d'ensemble", review: true },
  { path: "/traders", name: "02-comparaison-abc", title: "Comparaison A/B/C", review: true },
  { path: "/trading", name: "03-positions-ordres", title: "Positions et ordres", review: true },
  { path: "/trading?tab=performance", name: "03b-performances", title: "Performances", review: true },
  { path: "/decisions?id=d-1042", name: "04-decisions", title: "Décisions et justifications", review: true },
  { path: "/conversation", name: "05-conversation", title: "Conversation avec l'AI Trader", review: true },
  { path: "/lab", name: "06-research-lab", title: "AI Research Lab", review: true },
  { path: "/intelligence", name: "07-intelligence", title: "Intelligence financière", review: true },
  { path: "/risk", name: "08-risques", title: "Risques et incidents", review: true },
  { path: "/models", name: "09-modeles", title: "Modèles et fournisseurs" },
  { path: "/costs", name: "10-couts", title: "Coûts et abonnements" },
  { path: "/mandates", name: "11-mandats", title: "Mandats et autorisations" },
  { path: "/accounts", name: "11b-comptes", title: "Comptes et verrous" },
  { path: "/audit", name: "12-audit", title: "Journal d'audit" },
  { path: "/system", name: "13-systeme", title: "Services et intégrité" },
  { path: "/settings", name: "14-preferences", title: "Préférences" },
  { path: "/design-system", name: "15-design-system", title: "Système de composants" },
  { path: "/simulation", name: "16-simulation", title: "Simulation" },
  { path: "/lab/results", name: "17-resultats-exploratoires", title: "Résultats exploratoires" },
  { path: "/incidents", name: "18-incidents", title: "Incidents" },
];
const DESKTOP = { width: 1440, height: 1000, mobile: false, scale: 1 };
const PHONE = { width: 375, height: 812, mobile: true, scale: 2 };
const WIDTHS = [375, 768, 1280, 1440];
const THEMES = ["dark", "light"];
const PREFS_KEY = "traderia.ui.preferences.v1";
const AXE_TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa", "best-practice"];

const failures = [];
const notes = [];
const fail = (where, what) => failures.push(`${where}: ${what}`);

// ---------------------------------------------------------------------------------------------------------------
// Browser and DevTools protocol

function findBrowser() {
  const candidates = [
    process.env.BROWSER_BIN,
    "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
    "C:/Program Files/Microsoft/Edge/Application/msedge.exe",
    "C:/Program Files/Google/Chrome/Application/chrome.exe",
    "/usr/bin/microsoft-edge",
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
  ].filter(Boolean);
  const found = candidates.find((p) => existsSync(p));
  if (!found) throw new Error("No Chromium browser found; set BROWSER_BIN");
  return found;
}

const BROWSER_START_TIMEOUT_MS = 30_000;

/** Browser error output, for diagnosis: `BROWSER_LOG_DIR` (the CI artifact folder) or the temporary folder. */
function saveBrowserLog(text) {
  if (!text) return null;
  const dir = process.env.BROWSER_LOG_DIR ?? tmpdir();
  mkdirSync(dir, { recursive: true });
  const file = join(dir, "browser-stderr.txt");
  writeFileSync(file, text);
  return file;
}

async function launchBrowser() {
  const profile = mkdtempSync(join(tmpdir(), "traderia-browser-check-"));
  const child = spawn(
    findBrowser(),
    [
      "--headless=new",
      "--remote-debugging-port=0",
      "--remote-debugging-address=127.0.0.1",
      `--user-data-dir=${profile}`,
      "--no-first-run",
      "--no-default-browser-check",
      "--disable-extensions",
      "--disable-sync",
      "--hide-scrollbars",
      "--force-color-profile=srgb",
      "--font-render-hinting=none",
      "about:blank",
    ],
    { stdio: ["ignore", "ignore", "pipe"] },
  );
  // Keep the end of the browser's error output: written next to the check report if the browser fails to start.
  let stderr = "";
  child.stderr.on("data", (chunk) => {
    stderr = (stderr + chunk.toString()).slice(-64_000);
  });
  let exited = null;
  child.on("exit", (code, signal) => {
    exited = `code ${code}, signal ${signal}`;
  });
  const portFile = join(profile, "DevToolsActivePort");
  // A cold headless Chrome on a CI runner can take more than 10 s to open its port: wait up to 30 s.
  const deadline = Date.now() + BROWSER_START_TIMEOUT_MS;
  while (!existsSync(portFile) && exited === null && Date.now() < deadline) await sleep(100);
  if (!existsSync(portFile)) {
    const log = saveBrowserLog(stderr);
    throw new Error(
      `The browser did not open its DevTools port within ${BROWSER_START_TIMEOUT_MS / 1000} s` +
        (exited ? ` (exited: ${exited})` : "") +
        (log ? `; browser error output saved to ${log}` : ""),
    );
  }
  await sleep(100);
  const [port, path] = readFileSync(portFile, "utf8").trim().split("\n");
  return { child, profile, url: `ws://127.0.0.1:${port}${path}` };
}

class Cdp {
  #ws;
  #id = 0;
  #pending = new Map();
  #listeners = new Set();
  static async connect(url) {
    const cdp = new Cdp();
    cdp.#ws = new WebSocket(url);
    await new Promise((ok, ko) => {
      cdp.#ws.addEventListener("open", ok, { once: true });
      cdp.#ws.addEventListener("error", ko, { once: true });
    });
    cdp.#ws.addEventListener("message", (event) => {
      const msg = JSON.parse(event.data);
      if (msg.id && cdp.#pending.has(msg.id)) {
        const { ok, ko, method } = cdp.#pending.get(msg.id);
        cdp.#pending.delete(msg.id);
        if (msg.error) ko(new Error(`${method}: ${msg.error.message}`));
        else ok(msg.result);
      } else if (msg.method) {
        for (const listener of cdp.#listeners) listener(msg);
      }
    });
    return cdp;
  }
  send(method, params = {}, sessionId) {
    const id = ++this.#id;
    this.#ws.send(JSON.stringify({ id, method, params, sessionId }));
    return new Promise((ok, ko) => this.#pending.set(id, { ok, ko, method }));
  }
  on(listener) {
    this.#listeners.add(listener);
    return () => this.#listeners.delete(listener);
  }
  close() {
    this.#ws.close();
  }
}

class Page {
  constructor(cdp, sessionId) {
    this.cdp = cdp;
    this.sessionId = sessionId;
    this.console = [];
    cdp.on((msg) => {
      if (msg.sessionId !== sessionId) return;
      if (msg.method === "Runtime.consoleAPICalled" && msg.params.type === "error") {
        this.console.push(msg.params.args.map((a) => a.value ?? a.description ?? "").join(" "));
      }
      if (msg.method === "Runtime.exceptionThrown") {
        this.console.push(
          msg.params.exceptionDetails.exception?.description ?? msg.params.exceptionDetails.text,
        );
      }
      if (msg.method === "Log.entryAdded" && msg.params.entry.level === "error") {
        this.console.push(msg.params.entry.text);
      }
    });
  }
  static async open(cdp) {
    const { targetId } = await cdp.send("Target.createTarget", { url: "about:blank" });
    const { sessionId } = await cdp.send("Target.attachToTarget", { targetId, flatten: true });
    const page = new Page(cdp, sessionId);
    await Promise.all(["Page.enable", "Runtime.enable", "Log.enable"].map((m) => page.send(m)));
    return page;
  }
  send(method, params) {
    return this.cdp.send(method, params, this.sessionId);
  }
  async eval(expression) {
    const res = await this.send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
    if (res.exceptionDetails)
      throw new Error(res.exceptionDetails.exception?.description ?? "evaluation failed");
    return res.result.value;
  }
  async viewport({ width, height, mobile, scale }) {
    await this.send("Emulation.setDeviceMetricsOverride", {
      width,
      height,
      deviceScaleFactor: scale,
      mobile,
    });
    await this.send("Emulation.setTouchEmulationEnabled", { enabled: mobile });
  }
  async media(theme) {
    await this.send("Emulation.setEmulatedMedia", {
      features: [
        { name: "prefers-color-scheme", value: theme },
        { name: "prefers-reduced-motion", value: "reduce" },
      ],
    });
  }
  async goto(path) {
    const loaded = new Promise((ok) => {
      const off = this.cdp.on((msg) => {
        if (msg.sessionId === this.sessionId && msg.method === "Page.loadEventFired") {
          off();
          ok();
        }
      });
    });
    await this.send("Page.navigate", { url: base + path });
    await loaded;
    // Ready: fonts loaded, a heading rendered, no skeleton left, then two frames for charts to paint.
    for (let i = 0; i < 100; i++) {
      const ready = await this.eval(
        `document.fonts.status === "loaded" && !!document.querySelector("h1") && !document.querySelector("[data-skeleton]")`,
      );
      if (ready) break;
      await sleep(50);
    }
    await this.eval("new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)))");
    await sleep(150);
  }
  async key(key, { code = key, keyCode = 0, modifiers = 0 } = {}) {
    const common = { key, code, windowsVirtualKeyCode: keyCode, nativeVirtualKeyCode: keyCode, modifiers };
    await this.send("Input.dispatchKeyEvent", { type: "rawKeyDown", ...common });
    await this.send("Input.dispatchKeyEvent", { type: "keyUp", ...common });
  }
  async screenshot(file, format) {
    const { data } = await this.send("Page.captureScreenshot", {
      format,
      quality: format === "jpeg" ? 88 : undefined,
    });
    writeFileSync(file, Buffer.from(data, "base64"));
  }
}

// ---------------------------------------------------------------------------------------------------------------
// Server

async function startPreview() {
  if (!existsSync(join(UI, DIST, "index.html"))) throw new Error(`No build in ${DIST}/: build it first`);
  const port = 4173;
  const vite = join(UI, "node_modules", "vite", "bin", "vite.js");
  const child = spawn(process.execPath, [vite, "preview", "--outDir", DIST], {
    cwd: UI,
    stdio: "ignore",
  });
  const url = `http://127.0.0.1:${port}`;
  for (let i = 0; i < 100; i++) {
    try {
      if ((await fetch(url)).ok) return { child, url };
    } catch {
      // not listening yet
    }
    await sleep(100);
  }
  child.kill();
  throw new Error("vite preview did not start on 127.0.0.1:4173");
}

// ---------------------------------------------------------------------------------------------------------------
// Checks

const AXE_SOURCE = readFileSync(join(UI, "node_modules", "axe-core", "axe.min.js"), "utf8");

async function setPrefs(page, prefs) {
  await page.eval(
    `localStorage.setItem(${JSON.stringify(PREFS_KEY)}, ${JSON.stringify(JSON.stringify(prefs))})`,
  );
}

async function axe(page, where) {
  const already = await page.eval("typeof window.axe !== 'undefined'");
  if (!already) await page.eval(AXE_SOURCE);
  const result = await page.eval(
    `axe.run(document, { runOnly: { type: "tag", values: ${JSON.stringify(AXE_TAGS)} }, resultTypes: ["violations"] })
      .then((r) => r.violations.map((v) => ({ id: v.id, impact: v.impact,
        nodes: v.nodes.slice(0, 4).map((n) => n.target.join(" ") + (n.any[0]?.data?.contrastRatio
          ? " (" + n.any[0].data.contrastRatio + ":1, " + n.any[0].data.fgColor + " sur " + n.any[0].data.bgColor + ")" : "")),
        count: v.nodes.length })))`,
  );
  for (const v of result) fail(where, `axe ${v.id} (${v.impact}, ${v.count} nœuds) — ${v.nodes.join(" | ")}`);
}

async function overflow(page, where) {
  const res = await page.eval(`(() => {
    const doc = document.documentElement;
    if (doc.scrollWidth <= innerWidth + 1) return null;
    const out = [...document.querySelectorAll("body *")].filter((el) => {
      const r = el.getBoundingClientRect();
      if (r.right <= innerWidth + 1 || r.width === 0) return false;
      for (let p = el.parentElement; p; p = p.parentElement) {
        const ox = getComputedStyle(p).overflowX;
        if (ox === "auto" || ox === "scroll" || ox === "hidden" || ox === "clip") return false;
      }
      return true;
    }).slice(0, 3).map((el) => el.tagName.toLowerCase() + "." + [...el.classList].join("."));
    return doc.scrollWidth + " px > " + innerWidth + " px: " + out.join(", ");
  })()`);
  if (res) fail(where, `débordement horizontal ${res}`);

  // Content cut off by a container that hides its overflow (the page itself does not overflow then).
  // Deliberate truncation with an ellipsis, visually hidden text and scrolling containers are not counted.
  const clipped = await page.eval(`[...document.querySelectorAll("main *")].filter((el) => {
    const cs = getComputedStyle(el);
    if (cs.overflowX !== "hidden" && cs.overflowX !== "clip") return false;
    if (cs.textOverflow === "ellipsis" || el.clientWidth <= 1 || el.closest(".visually-hidden")) return false;
    return el.scrollWidth > el.clientWidth + 2;
  }).slice(0, 3).map((el) => el.tagName.toLowerCase() + "." + [...el.classList].join(".") + " ("
    + el.scrollWidth + " > " + el.clientWidth + " px)")`);
  if (clipped.length) fail(where, `contenu rogné ${clipped.join(", ")}`);
}

// French figures use a decimal comma: a number such as « 1.96 » in visible text was not formatted with Intl.
// Identifiers and code (monospace or <code>) are exempt, and so are milestone and version numbers (« jalon 4.7 »,
// « v2 », « régimes 2.3 »), read in the text of the parent element because React splits « jalon {n} » in two nodes.
async function decimalFormat(page, where) {
  const found = await page.eval(`(() => {
    const out = [];
    // Written without backslashes: this source sits inside a template literal.
    const number = /(?<![0-9.,A-Za-z_-])[0-9]+[.][0-9]+(?![0-9.A-Za-z_-])/g;
    const label = /(jalon|version|régimes|v)[ ]*$/i;
    const walker = document.createTreeWalker(document.querySelector("main"), NodeFilter.SHOW_TEXT);
    for (let n = walker.nextNode(); n; n = walker.nextNode()) {
      const el = n.parentElement;
      if (!el || el.closest("code, kbd, .mono, .visually-hidden")) continue;
      const text = el.textContent;
      const offset = text.indexOf(n.textContent);
      for (const m of n.textContent.matchAll(number)) {
        if (!label.test(text.slice(0, offset + m.index))) out.push("« " + text.trim().slice(0, 60) + " »");
      }
    }
    return [...new Set(out)].slice(0, 4);
  })()`);
  if (found.length) fail(where, `nombre au format anglais ${found.join(", ")}`);
}

const DESCRIBE = `(el) => el ? (el.tagName.toLowerCase() + (el.id ? "#" + el.id : "")
  + (el.getAttribute("aria-label") ? "[" + el.getAttribute("aria-label") + "]" : "")
  + " « " + (el.textContent || "").trim().slice(0, 30) + " »") : "aucun"`;

async function keyboard(page, path, prefix = "") {
  const where = `${prefix}clavier ${path}`;
  await page.goto(path);
  await page.key("Tab", { keyCode: 9 });
  const first = await page.eval(`(${DESCRIBE})(document.activeElement)`);
  const firstIsSkip = await page.eval(`document.activeElement?.getAttribute("href") === "#content"`);
  if (!firstIsSkip) fail(where, `le premier arrêt de tabulation n'est pas le lien d'évitement (${first})`);

  const seen = new Set();
  for (let i = 0; i < 70; i++) {
    const info = await page.eval(`(() => {
      const el = document.activeElement;
      if (!el || el === document.body) return null;
      const cs = getComputedStyle(el);
      const r = el.getBoundingClientRect();
      // SVG marks draw their focus ring as a stroke on a child shape (outline does not apply to SVG content).
      const svgRing = el instanceof SVGElement
        && [...el.querySelectorAll("rect, path, circle")].some((c) => getComputedStyle(c).stroke !== "none"
          && parseFloat(getComputedStyle(c).strokeWidth) > 0 && getComputedStyle(c).strokeOpacity !== "0");
      const ring = (cs.outlineStyle !== "none" && parseFloat(cs.outlineWidth) > 0) || cs.boxShadow !== "none" || svgRing;
      const visible = r.width > 0 && r.height > 0 && r.bottom > 0 && r.top < innerHeight && r.right > 0 && r.left < innerWidth;
      return { id: (${DESCRIBE})(el), ring, visible, key: el.outerHTML.slice(0, 120) + r.top + r.left };
    })()`);
    if (info) {
      if (!info.ring) fail(where, `pas d'indicateur de focus visible sur ${info.id}`);
      if (!info.visible) fail(where, `élément focalisé hors de l'écran : ${info.id}`);
      seen.add(info.key);
    }
    await page.key("Tab", { keyCode: 9 });
  }
  if (seen.size < 10)
    fail(where, `seulement ${seen.size} arrêts distincts en 70 tabulations (piège possible)`);
  notes.push(
    `${where} : ${seen.size} arrêts de tabulation distincts, indicateur de focus vérifié sur chacun`,
  );
}

/**
 * Phone behaviours that captures cannot prove (owner review, 2026-12-08): priorities first on the overview, no
 * active-looking emergency command, every tab visible, tables as labelled cards with nothing hidden.
 */
async function phone(page) {
  await page.goto("/");
  const order = await page.eval(`(() => {
    const strip = document.querySelector('section[aria-label="À surveiller en premier"]');
    const traders = [...document.querySelectorAll("h2")].find((h) => h.textContent.includes("Traders de la campagne"));
    if (!strip) return "absent";
    const r = strip.getBoundingClientRect();
    if (r.height === 0) return "masqué";
    if (traders && traders.getBoundingClientRect().top < r.top) return "après les traders";
    const text = strip.textContent;
    for (const t of ["Incidents ouverts", "Protections", "Arrêt d'urgence", "Fraîcheur et provenance"])
      if (!text.includes(t)) return "sans « " + t + " »";
    return "ok";
  })()`);
  if (order !== "ok") fail("téléphone /", `bandeau des priorités : ${order}`);
  const killButtons = await page.eval(`[...document.querySelectorAll("button")]
    .filter((b) => /arrêt d.urgence/i.test(b.textContent) && b.getBoundingClientRect().height > 0
      && !b.disabled && b.getAttribute("aria-disabled") !== "true" && !b.hasAttribute("data-disabled")).length`);
  if (killButtons !== 0) fail("téléphone /", "commande d'arrêt d'urgence présentée comme active");

  for (const path of ["/trading", "/lab"]) {
    await page.goto(path);
    const hidden = await page.eval(`[...document.querySelectorAll('[role="tab"]')]
      .filter((t) => { const r = t.getBoundingClientRect(); return r.width === 0 || r.left < 0 || r.right > innerWidth; })
      .map((t) => t.textContent.trim())`);
    if (hidden.length) fail(`téléphone ${path}`, `onglets hors de l'écran : ${hidden.join(", ")}`);
  }

  for (const path of ["/trading", "/trading?tab=orders", "/lab", "/audit", "/intelligence"]) {
    await page.goto(path);
    const state = await page.eval(`(() => {
      const cards = document.querySelectorAll("li dl dt");
      const unlabelled = [...document.querySelectorAll("li dl > div")].filter((d) => !d.querySelector("dt")?.textContent.trim());
      return { labels: cards.length, unlabelled: unlabelled.length };
    })()`);
    if (state.labels === 0)
      fail(`téléphone ${path}`, "aucune fiche étiquetée (tableau non adapté au téléphone)");
    if (state.unlabelled) fail(`téléphone ${path}`, `${state.unlabelled} champ(s) de fiche sans étiquette`);
  }
  await keyboard(page, "/trading?tab=orders", "téléphone ");
  await keyboard(page, "/", "téléphone ");
  notes.push(
    "téléphone : priorités en tête de la vue d'ensemble, aucun arrêt d'urgence actif, onglets visibles, fiches étiquetées",
  );
}

async function palette(page) {
  const where = "clavier palette Ctrl+K";
  await page.goto("/");
  await page.key("k", { code: "KeyK", keyCode: 75, modifiers: 2 });
  await sleep(400);
  const open = await page.eval(`!!document.querySelector('[role="dialog"]')`);
  if (!open) return fail(where, "Ctrl+K n'ouvre pas la palette");
  const focusInDialog = await page.eval(`!!document.activeElement?.closest('[role="dialog"]')`);
  if (!focusInDialog) fail(where, "le focus n'entre pas dans la palette");
  await page.send("Input.insertText", { text: "audit" });
  await sleep(200);
  await page.key("Enter", { keyCode: 13 });
  await sleep(500);
  const path = await page.eval("location.pathname");
  if (path !== "/audit") fail(where, `Entrée sur « audit » mène à ${path} au lieu de /audit`);
  await page.key("k", { code: "KeyK", keyCode: 75, modifiers: 2 });
  await sleep(300);
  await page.key("Escape", { code: "Escape", keyCode: 27 });
  await sleep(300);
  const closed = await page.eval(`!document.querySelector('[role="dialog"]')`);
  if (!closed) fail(where, "Échap ne ferme pas la palette");
  notes.push(`${where} : ouverture, focus, filtre, Entrée et Échap vérifiés`);
}

async function measurePerformance(page) {
  await page.goto("/");
  const perf = await page.eval(`new Promise((resolve) => {
    const nav = performance.getEntriesByType("navigation")[0];
    new PerformanceObserver((list) => {
      const entries = list.getEntries();
      resolve({ dcl: Math.round(nav.domContentLoadedEventEnd), lcp: Math.round(entries.at(-1).startTime) });
    }).observe({ type: "largest-contentful-paint", buffered: true });
  })`);
  notes.push(
    `performance (vue d'ensemble, build local, sans limitation réseau) : DOMContentLoaded ${perf.dcl} ms, LCP ${perf.lcp} ms`,
  );
}

// ---------------------------------------------------------------------------------------------------------------
// Gallery

function writeGallery(dir, shots) {
  const esc = (s) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;");
  const sections = ROUTES.filter((r) => shots.some((s) => s.route === r))
    .map((r) => {
      const own = shots.filter((s) => s.route === r);
      const fig = (s) =>
        `<figure class="${s.kind}"><a href="${s.file}"><img loading="lazy" src="${s.file}" alt="${esc(r.title)}, ${s.label}"></a><figcaption>${s.label} — <code>${s.file}</code></figcaption></figure>`;
      return `<section id="${r.name}"><h2>${esc(r.title)} <small><code>${esc(r.path)}</code></small></h2>
<div class="row">${own
        .filter((s) => s.kind === "desktop")
        .map(fig)
        .join("")}</div>
<div class="row phones">${own
        .filter((s) => s.kind === "phone")
        .map(fig)
        .join("")}</div></section>`;
    })
    .join("\n");
  const toc = ROUTES.filter((r) => shots.some((s) => s.route === r))
    .map((r) => `<a href="#${r.name}">${esc(r.title)}</a>`)
    .join("");
  writeFileSync(
    join(dir, "index.html"),
    `<!doctype html><html lang="fr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>TraderIA — captures du jalon 4.1</title>
<style>
:root{color-scheme:light dark;font-family:system-ui,sans-serif;background:#1b1d21;color:#e9ebef}
body{margin:0;padding:24px 32px 64px;max-width:1800px}
h1{font-size:22px;margin:0 0 6px}p{color:#aeb5bf;margin:0 0 16px;max-width:110ch;line-height:1.5}
nav{display:flex;flex-wrap:wrap;gap:6px 14px;margin:0 0 24px;font-size:14px}a{color:#8fc5ff}
section{border-top:1px solid #353c46;padding-top:16px;margin-top:28px}h2{font-size:18px;margin:0 0 12px}
small{font-weight:400;color:#8a929d}.row{display:grid;grid-template-columns:repeat(auto-fit,minmax(520px,1fr));gap:16px}
.row.phones{grid-template-columns:repeat(auto-fill,minmax(220px,260px));margin-top:16px}
figure{margin:0}img{width:100%;height:auto;border:1px solid #353c46;border-radius:6px;display:block}
figcaption{font-size:12px;color:#aeb5bf;margin-top:6px}code{font-size:12px}
.warn{border:1px solid #b197fc;background:rgb(177 151 252/.12);padding:10px 14px;border-radius:6px;color:#e9ebef}
</style></head><body>
<h1>TraderIA — captures du jalon 4.1</h1>
<p class="warn"><strong>Maquettes sur données fictives (SIMULATED)</strong>, horloge figée au 07/12/2026 14:30 UTC.
Aucune valeur n'est une mesure XM ; l'interface n'est reliée à aucun terminal ni compte.</p>
<p>Bureau : 1440 × 1000 px. Téléphone : 375 × 812 px (densité 2). Thèmes sombre et clair. Produites par
<code>ui/scripts/browser-check.mjs</code> dans Edge sans interface, le ${new Date().toISOString().slice(0, 10)}.
Cliquer une image pour l'ouvrir en taille réelle.</p>
<nav>${toc}</nav>
${sections}
</body></html>`,
  );
}

async function captures(page, dir) {
  mkdirSync(dir, { recursive: true });
  const shots = [];
  for (const theme of THEMES) {
    const label = theme === "dark" ? "sombre" : "clair";
    await page.media(theme);
    await page.viewport(DESKTOP);
    for (const route of ROUTES) {
      await page.goto(route.path);
      const file = `${route.name}-${label}-1440.png`;
      await page.screenshot(join(dir, file), "png");
      shots.push({ route, file, kind: "desktop", label: `bureau, ${label}` });
    }
    await page.viewport(PHONE);
    for (const route of ROUTES.filter((r) => r.review)) {
      await page.goto(route.path);
      const file = `${route.name}-${label}-375.jpg`;
      await page.screenshot(join(dir, file), "jpeg");
      shots.push({ route, file, kind: "phone", label: `téléphone, ${label}` });
    }
  }
  writeGallery(dir, shots);
  notes.push(`captures : ${shots.length} fichiers et index.html dans ${dir}`);
}

// ---------------------------------------------------------------------------------------------------------------
// Operational mode (milestone 4.2)

const API_PORT = 8765;
const SAMPLE = JSON.parse(readFileSync(join(UI, "scripts", "api-sample.json"), "utf8"));
const NO_SOURCE_ROUTES = ["/traders", "/trading", "/decisions", "/lab", "/audit"];

async function portIsFree(port) {
  return new Promise((ok) => {
    const probe = createServer();
    probe.once("error", () => ok(false));
    probe.listen(port, "127.0.0.1", () => probe.close(() => ok(true)));
  });
}

/** Moves every instant of a sample by the same delta: read time, heartbeats and ages stay coherent. */
function shiftInstants(value, delta) {
  if (Array.isArray(value)) return value.map((v) => shiftInstants(v, delta));
  if (value && typeof value === "object")
    return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, shiftInstants(v, delta)]));
  if (typeof value === "string" && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z$/.test(value))
    return new Date(Date.parse(value) + delta).toISOString().replace(".000Z", "Z");
  return value;
}

/** Stub of the read API: GET only, loopback only, the sample bodies with the same no-store header. */
async function startStubApi() {
  const server = createServer((req, res) => {
    const name = (req.url ?? "").replace(/^\/api\/v1\//, "");
    if (req.method !== "GET" || !(name in SAMPLE) || name.startsWith("_")) {
      res.writeHead(404, { "Content-Type": "application/json", "Cache-Control": "no-store" });
      res.end('{"error":"not_found"}');
      return;
    }
    const body = shiftInstants(SAMPLE[name], Date.now() - Date.parse(SAMPLE[name].meta.generated_at));
    res.writeHead(200, { "Content-Type": "application/json", "Cache-Control": "no-store" });
    res.end(JSON.stringify(body));
  });
  await new Promise((ok) => server.listen(API_PORT, "127.0.0.1", ok));
  return server;
}

async function waitForText(page, pattern, where) {
  for (let i = 0; i < 120; i++) {
    if (await page.eval(`${pattern}.test(document.body.innerText)`)) return true;
    await sleep(100);
  }
  fail(where, `texte attendu absent : ${pattern}`);
  return false;
}

/** Common checks of the operational overview: priorities before any other block, no command, no mock-up. */
async function operationalOverview(page, where) {
  const state = await page.eval(`(() => {
    const prio = document.querySelector("#health-priorities")?.closest("section");
    const services = document.querySelector("#health-services");
    if (!prio || !services) return "bloc absent";
    if (prio.getBoundingClientRect().height === 0) return "priorités masquées";
    const blocks = [...document.querySelectorAll("main section[id^='health-']")];
    if (blocks.some((b) => b.getBoundingClientRect().top < prio.getBoundingClientRect().top)) return "priorités pas en tête";
    if (/Maquette — données fictives/.test(document.body.innerText)) return "bandeau de maquette en mode opérationnel";
    const live = [...document.querySelectorAll("button")].filter((b) => /arrêt d.urgence|déclencher/i.test(b.textContent)
      && !b.disabled && b.getAttribute("aria-disabled") !== "true");
    if (live.length) return "commande d'arrêt d'urgence active";
    return "ok";
  })()`);
  if (state !== "ok") fail(where, state);
}

/**
 * Operational /system (owner decision of 2026-12-17, 21:42): it reads /services and /integrity, and the D11 observation
 * report from /observation (owner, RACCORD-A, 2026-12-20), always labelled historical, never a live connection. With
 * the stub API each section shows its reading; without an API each section says « injoignable ». Never « non
 * disponible », never mock content, never the accounts, never a read presented as fresh while the clock is not
 * qualified (D3).
 */
async function operationalSystem(page, where, live) {
  await operationalOverview(page, where);
  const state = await page.eval(`(() => {
    const t = document.body.innerText;
    if (!/Services et intégrité/.test(document.querySelector("h1")?.innerText ?? "")) return "titre absent";
    if (/Non disponible : aucune source opérationnelle/.test(t)) return "« non disponible » alors que l'écran a une source";
    if (/Maquette — données fictives|Points de contrôle|Connecteur MT5/.test(t))
      return "contenu de maquette en mode opérationnel";
    if (!document.querySelector("section[aria-label='Horloge non qualifiée']")) return "bandeau d'horloge absent";
    if (/À jour/.test(t)) return "lecture présentée comme fraîche, horloge non qualifiée";
    if (document.querySelector("#health-accounts")) return "comptes affichés sur /system";
    const expected = ${live}
      ? {
          "health-services": /En marche/,
          "health-integrity": /Vérifiée/,
          "health-queues": /control\\.intents/,
          "health-observation": /Observation historique, pas une connexion active[\\s\\S]*Lecture complète[\\s\\S]*non disponible/,
        }
      : {
          "health-protections": /injoignable/,
          "health-services": /injoignable/,
          "health-integrity": /injoignable/,
          "health-queues": /injoignable/,
          "health-observation": /injoignable/,
        };
    for (const [id, pattern] of Object.entries(expected)) {
      const block = document.querySelector("#" + id);
      if (!block) return id + " absent";
      if (!pattern.test(block.innerText)) return id + " : attendu " + pattern;
    }
    if (!${live} && /En marche/.test(t)) return "valeur affichée sans lecture : En marche";
    return "ok";
  })()`);
  if (state !== "ok") fail(where, state);
}

/**
 * Operational /mandates and /risk (coordination ruling of 2026-12-18): they read /mandates and /risk only. With the
 * stub API each section shows its reading; without an API each section says « injoignable ». Never « non disponible »,
 * never mock content, no live action; drafts and incidents say they have no operational source; a usage not read is
 * « Non lue », never zero.
 */
const GOVERNANCE = {
  "/mandates": {
    title: "Mandats et autorisations",
    live: { "gov-mandates": "/m1-demo/", "gov-drafts": "/aucune source opérationnelle/" },
    down: ["gov-mandates"],
  },
  "/risk": {
    title: "Risques et incidents",
    live: {
      // The stub declares SIMULATION: its stop lives in a file the screen does not read, and it says where to look.
      "gov-protections": "/Non lu par cet écran[\\s\\S]*traderia kill-switch status --simulation/",
      "gov-limits": "/Non lue/",
      "gov-budget": "/Aucun budget global enregistré/",
      "gov-incidents": "/aucune source opérationnelle/",
    },
    down: ["gov-protections", "gov-limits", "gov-budget"],
  },
};

async function operationalGovernance(page, path, where, live) {
  const spec = GOVERNANCE[path];
  const expected = live ? Object.entries(spec.live) : spec.down.map((id) => [id, "/injoignable/"]);
  const state = await page.eval(`(() => {
    const t = document.body.innerText;
    if (!${JSON.stringify(spec.title)}.length || !(document.querySelector("h1")?.innerText ?? "").includes(${JSON.stringify(spec.title)}))
      return "titre absent";
    if (/Non disponible : aucune source opérationnelle/.test(t)) return "« non disponible » alors que l'écran a une source";
    if (/Maquette — données fictives|dr-12|INC-007/.test(t)) return "contenu de maquette en mode opérationnel";
    if (!document.querySelector("section[aria-label='Horloge non qualifiée']")) return "bandeau d'horloge absent";
    const live = [...document.querySelectorAll("button")].filter((b) =>
      /signer|envoyer|déclencher|acheter|vendre|clôturer|fermer|retirer|déposer|transférer|réarmer/i.test(b.textContent)
      && !b.disabled && b.getAttribute("aria-disabled") !== "true");
    if (live.length) return "action active : " + live[0].textContent;
    for (const [id, source] of ${JSON.stringify(expected)}) {
      const block = document.querySelector("#" + id);
      if (!block) return id + " absent";
      const pattern = new RegExp(source.slice(1, -1));
      if (!pattern.test(block.innerText)) return id + " : attendu " + source;
    }
    if (!${live} && /En vigueur|m1-demo/.test(t)) return "valeur affichée sans lecture";
    if (${live} && [...document.querySelectorAll("#gov-limits td")].some((c) => /^0([,.]0+)?\b/.test(c.innerText.trim())))
      return "utilisation affichée à zéro";
    return "ok";
  })()`);
  if (state !== "ok") fail(where, state);
}

/**
 * Operational /accounts (option O1): read-only units A, B, C, R, lab and the real line. With the stub API: six unit
 * cards, a single « Verrouillé » (the real line), no unlock wording. Without an API: « injoignable » and no unit.
 * Always: no input, form, select, text area or button in the content, never mock content.
 */
async function operationalAccountUnits(page, where, live) {
  const state = await page.eval(`(() => {
    const main = document.querySelector("main");
    if (!main) return "contenu absent";
    if (!(document.querySelector("h1")?.innerText ?? "").includes("Comptes et verrous")) return "titre absent";
    if (main.querySelector("input, form, select, textarea, button, [role='button']")) return "contrôle interactif présent";
    const t = main.innerText;
    if (/Maquette — données fictives/.test(t)) return "contenu de maquette en mode opérationnel";
    if (/satisfait|déverrouill|procédure|unlock/i.test(t)) return "formulation de déverrouillage";
    const units = main.querySelectorAll("article[data-unit]").length;
    const locks = (t.match(/Verrouillé/g) ?? []).length;
    if (${live}) {
      if (units !== 6) return units + " unités au lieu de 6";
      if (locks !== 1) return locks + " verrous au lieu de 1";
    } else {
      if (units !== 0 || locks !== 0) return "unité affichée sans lecture";
      if (!/injoignable/.test(t)) return "échec de lecture non signalé";
    }
    return "ok";
  })()`);
  if (state !== "ok") fail(where, state);
}

/**
 * Operational /lab: the simulated sessions read from /simulations, in R only, with the « aucune mesure XM » mention.
 * With the stub API: the validated session and the refused file (name and reason, no figure); the rest of the lab
 * stays « non disponible ». Without an API: the sessions block says « injoignable ». Never mock content.
 */
async function operationalLab(page, where, live) {
  const state = await page.eval(`(() => {
    const t = document.body.innerText;
    if (!/aucune mesure XM/.test(t)) return "mention « aucune mesure XM » absente";
    if (/Maquette — données fictives|exp-0/.test(t)) return "contenu de maquette en mode opérationnel";
    const sessions = document.querySelector("#lab-sessions");
    const rest = document.querySelector("#lab-rest");
    if (!sessions || !rest) return "bloc des séances ou du reste du laboratoire absent";
    if (!/Non disponible : aucune source opérationnelle/.test(rest.innerText)) return "reste du laboratoire sans « non disponible »";
    if (!${live}) return /injoignable/.test(sessions.innerText) && !sessions.querySelector("table") ? "ok" : "séance affichée sans lecture";
    if (!sessions.innerText.includes("seance-exemple.json")) return "séance validée absente";
    if (!/[+]1,00[ ]R/.test(sessions.innerText.replace(/[\u00a0\u202f]/g, " "))) return "total en R absent";
    if (!sessions.innerText.includes("Dernière clôture (heure simulée)")) return "colonne « Dernière clôture (heure simulée) » absente";
    if (!sessions.innerText.includes("Fraîcheur du rapport inconnue")) return "« Fraîcheur du rapport inconnue » absente";
    // The stub shifts every instant by the same amount: in the sample, the latest close is 30 min after generated_at.
    const row = [...sessions.querySelectorAll("tr")].find((r) => r.innerText.includes("seance-exemple.json"));
    const close = row?.querySelector("td:last-child time");
    if (!close || !close.parentElement.innerText.includes("UTC")) return "heure de la dernière clôture absente";
    const reads = [...sessions.querySelectorAll("time")].filter((x) => !row.contains(x)).map((x) => Date.parse(x.dateTime));
    if (!reads.some((at) => Date.parse(close.dateTime) - at === 30 * 60 * 1000)) return "dernière clôture : pas la plus tardive";
    const refused = [...sessions.querySelectorAll("table")].find((x) => x.innerText.includes("copie-modifiee.json"));
    if (!refused) return "fichier refusé absent";
    if (/[0-9]/.test(refused.innerText.replace("copie-modifiee.json", ""))) return "chiffre dans un refus";
    return "ok";
  })()`);
  if (state !== "ok") fail(where, state);
}

const SIMULATED_STAMP = "Capture de référence — API factice SIMULATED — aucune mesure XM";

/**
 * Reference captures of the operational screens on the stub API (`--captures`), outside the repository. Each image
 * carries a stamp, so that it can never be read as an XM measure, and its file name starts with `simulated-`.
 */
async function referenceShot(page, name) {
  if (!capturesDir) return;
  mkdirSync(capturesDir, { recursive: true });
  await page.eval(`(() => {
    const stamp = document.createElement("div");
    stamp.id = "simulated-stamp";
    stamp.textContent = ${JSON.stringify(SIMULATED_STAMP)};
    stamp.setAttribute("style", "position:fixed;left:0;right:0;bottom:0;z-index:2147483647;padding:6px 12px;"
      + "background:#7a1f1f;color:#fff;font:600 13px/1.4 system-ui,sans-serif;text-align:center;");
    document.body.appendChild(stamp);
  })()`);
  await page.screenshot(join(capturesDir, `simulated-${name}.png`), "png");
  await page.eval(`document.querySelector("#simulated-stamp")?.remove()`);
}

/** Targeted captures of the operational overview (`--captures`), outside the repository. */
async function shot(page, name, full = false) {
  if (!capturesDir) return;
  mkdirSync(capturesDir, { recursive: true });
  if (full) {
    const height = await page.eval("Math.ceil(document.documentElement.scrollHeight)");
    await page.send("Emulation.setDeviceMetricsOverride", {
      width: 375,
      height,
      deviceScaleFactor: 2,
      mobile: true,
    });
    await sleep(200);
  }
  await page.screenshot(join(capturesDir, `${name}.png`), "png");
  if (full) await page.viewport(PHONE);
}

async function runOperational(page) {
  if (!(await portIsFree(API_PORT))) {
    fail("opérationnel", `le port ${API_PORT} est occupé : arrêtez l'API locale avant ce contrôle`);
    return;
  }
  // A. No API: unavailable everywhere, unknown environment, no zero, no fixture.
  for (const theme of THEMES) {
    await page.media(theme);
    for (const vp of [DESKTOP, PHONE]) {
      await page.viewport(vp);
      await page.goto("/");
      const where = `opérationnel sans API ${theme} ${vp.width} /`;
      await waitForText(page, /API locale injoignable/, where);
      await operationalOverview(page, where);
      const leaks = await page.eval(`(() => {
        const t = document.body.innerText;
        return [/En marche/, /Vérifiée/, /Prêts/, /100,00/, /Simulation\\b/].filter((r) => r.test(t)).map(String);
      })()`);
      if (leaks.length) fail(where, `valeur affichée sans lecture : ${leaks.join(", ")}`);
      if (!(await page.eval(`/Inconnu/.test(document.querySelector("header")?.innerText ?? "")`)))
        fail(where, "environnement non marqué « Inconnu »");
      await axe(page, `axe ${where}`);
      await overflow(page, where);
      await shot(page, `op-sans-api-${theme}-${vp.width}`);
      await page.goto("/system");
      const system = `opérationnel sans API ${theme} ${vp.width} /system`;
      await waitForText(page, /API locale injoignable/, system);
      await operationalSystem(page, system, false);
      await axe(page, `axe ${system}`);
      await overflow(page, system);
      for (const path of Object.keys(GOVERNANCE)) {
        await page.goto(path);
        const governance = `opérationnel sans API ${theme} ${vp.width} ${path}`;
        await waitForText(page, /API locale injoignable/, governance);
        await operationalGovernance(page, path, governance, false);
        await axe(page, `axe ${governance}`);
        await overflow(page, governance);
      }
      await page.goto("/lab");
      const lab = `opérationnel sans API ${theme} ${vp.width} /lab`;
      await waitForText(page, /API locale injoignable/, lab);
      await operationalLab(page, lab, false);
      await axe(page, `axe ${lab}`);
      await overflow(page, lab);
      await page.goto("/accounts");
      const units = `opérationnel sans API ${theme} ${vp.width} /accounts`;
      await waitForText(page, /API locale injoignable/, units);
      await operationalAccountUnits(page, units, false);
      await axe(page, `axe ${units}`);
      await overflow(page, units);
    }
  }
  page.console.length = 0; // failed /api/ requests log network errors: expected without an API
  notes.push(
    "opérationnel sans API : « injoignable » partout, environnement inconnu, aucun zéro ni maquette, axe 2 thèmes × 1440/375 ; /system, /mandates, /risk et /lab « injoignable » section par section",
  );

  // B. Stub API with SIMULATED responses.
  const stub = await startStubApi();
  try {
    for (const theme of THEMES) {
      await page.media(theme);
      for (const vp of [DESKTOP, PHONE]) {
        await page.viewport(vp);
        await page.goto("/");
        const where = `opérationnel API factice ${theme} ${vp.width} /`;
        await waitForText(page, /En marche/, where);
        await operationalOverview(page, where);
        if (
          vp === DESKTOP &&
          !(await page.eval(`document.body.innerText.includes("Aucune donnée XM n'est lue pour ce compte.")`))
        )
          fail(where, "compte sans relevé sans « aucune donnée XM »");
        await axe(page, `axe ${where}`);
        await shot(page, `op-api-factice-${theme}-${vp.width}`, vp.mobile);
        await referenceShot(page, `vue-ensemble-${theme}-${vp.width}`);
        await page.goto("/system");
        const system = `opérationnel API factice ${theme} ${vp.width} /system`;
        await waitForText(page, /En marche/, system);
        await operationalSystem(page, system, true);
        await axe(page, `axe ${system}`);
        await overflow(page, system);
        await referenceShot(page, `system-${theme}-${vp.width}`);
        for (const path of Object.keys(GOVERNANCE)) {
          await page.goto(path);
          const governance = `opérationnel API factice ${theme} ${vp.width} ${path}`;
          await waitForText(page, path === "/mandates" ? /m1-demo/ : /Non lue/, governance);
          await operationalGovernance(page, path, governance, true);
          await axe(page, `axe ${governance}`);
          await overflow(page, governance);
          await referenceShot(page, `${path.slice(1)}-${theme}-${vp.width}`);
        }
        await page.goto("/lab");
        const lab = `opérationnel API factice ${theme} ${vp.width} /lab`;
        await waitForText(page, /seance-exemple\.json/, lab);
        await operationalLab(page, lab, true);
        await axe(page, `axe ${lab}`);
        await overflow(page, lab);
        await referenceShot(page, `lab-${theme}-${vp.width}`);
        await page.goto("/accounts");
        const units = `opérationnel API factice ${theme} ${vp.width} /accounts`;
        await waitForText(page, /Verrouillé/, units);
        await operationalAccountUnits(page, units, true);
        await axe(page, `axe ${units}`);
        await overflow(page, units);
      }
    }
    await page.media("dark");
    for (const width of WIDTHS) {
      await page.viewport({ ...(width < 768 ? PHONE : DESKTOP), width });
      await page.goto("/");
      await waitForText(page, /En marche/, `responsive ${width}`);
      await overflow(page, `opérationnel responsive ${width} /`);
    }
    await page.viewport(PHONE);
    await page.goto("/");
    await waitForText(page, /En marche/, "téléphone");
    const cards = await page.eval(`document.querySelectorAll("#health-services li dl dt").length`);
    if (cards === 0) fail("opérationnel téléphone /", "services non présentés en fiches étiquetées");
    // Phone folds: each long block has a disclosure button; folded, it keeps a one-line state and shortens the page.
    const folded = await page.eval(`(async () => {
      const ids = ["health-services", "health-integrity", "health-queues", "health-accounts"];
      const toggles = ids.map((id) => document.querySelector("#" + id + " h2 button[aria-expanded]"));
      if (toggles.some((b) => !b)) return "bouton de repli absent";
      if (document.querySelector("#health-protections h2 button")) return "protections repliables";
      const before = document.documentElement.scrollHeight;
      for (const b of toggles) if (b.getAttribute("aria-expanded") === "true") b.click();
      await new Promise((r) => setTimeout(r, 100));
      for (const id of ids) {
        const line = document.querySelector("#" + id + "-body")?.innerText.trim() ?? "";
        if (!line) return id + " : état replié vide";
      }
      if (document.documentElement.scrollHeight >= before) return "le repli ne raccourcit pas la page";
      return "ok";
    })()`);
    if (folded !== "ok") fail("opérationnel téléphone repli /", folded);
    await axe(page, "axe opérationnel téléphone replié /");
    await overflow(page, "opérationnel téléphone replié /");
    await shot(page, "op-api-factice-dark-375-replie", true);
    await page.goto("/");
    await waitForText(page, /En marche/, "téléphone");
    await keyboard(page, "/", "opérationnel téléphone ");
    await page.viewport(DESKTOP);
    await keyboard(page, "/", "opérationnel ");
    for (const path of NO_SOURCE_ROUTES) {
      await page.goto(path);
      const where = `opérationnel ${path}`;
      await waitForText(page, /Non disponible : aucune source opérationnelle/, where);
      if (await page.eval(`/Maquette — données fictives|d-1042/.test(document.body.innerText)`))
        fail(where, "contenu de maquette en mode opérationnel");
      if (!(await page.eval(`document.body.innerText.includes("Aucune donnée XM n'est lue par cette vue.")`)))
        fail(where, "« aucune donnée XM » absent");
      await axe(page, `axe ${where}`);
      if (path === NO_SOURCE_ROUTES[0]) await referenceShot(page, `sans-source-${path.slice(1)}`);
    }
    for (const line of page.console) fail("console opérationnel", line.slice(0, 200));
    notes.push(
      `opérationnel API factice (SIMULATED) : priorités en tête, aucune commande, axe 2 thèmes × 1440/375, débordement ${WIDTHS.join("/")} px, clavier, /system lu sur /services, /integrity et /observation (D11 historique), /mandates et /risk lus sur leurs routes, /lab lu sur /simulations, « aucune donnée XM » sur le compte sans relevé et sur ${NO_SOURCE_ROUTES.length} vues « non disponible »${capturesDir ? `, captures de référence SIMULATED dans ${capturesDir}` : ""}`,
    );
  } finally {
    await new Promise((ok) => stub.close(ok));
  }
}
// ---------------------------------------------------------------------------------------------------------------

class OperationalDone extends Error {}

const started = Date.now();
const server = base ? null : await startPreview();
base ??= server.url;
const browser = await launchBrowser();
const cdp = await Cdp.connect(browser.url);
try {
  const page = await Page.open(cdp);
  await page.media("dark");
  await page.viewport(DESKTOP);
  if (operational) {
    await runOperational(page);
    throw new OperationalDone();
  }
  await page.goto("/");

  // 1. axe-core in the real browser: every route, both themes, both P&L palettes on desktop; both themes on phone.
  for (const theme of THEMES) {
    await page.media(theme);
    for (const pnl of ["classic", "accessible"]) {
      await setPrefs(page, { theme: "system", density: "comfortable", pnl, sidebarCollapsed: false });
      await page.viewport(DESKTOP);
      for (const route of ROUTES) {
        await page.goto(route.path);
        await axe(page, `axe ${theme} ${pnl} 1440 ${route.path}`);
      }
    }
    await setPrefs(page, {
      theme: "system",
      density: "comfortable",
      pnl: "classic",
      sidebarCollapsed: false,
    });
    await page.viewport(PHONE);
    for (const route of ROUTES) {
      await page.goto(route.path);
      await axe(page, `axe ${theme} 375 ${route.path}`);
    }
  }
  notes.push(
    `axe-core ${ROUTES.length} routes × 2 thèmes × (2 palettes P&L à 1440 px + 375 px), contraste compris`,
  );

  // 2. Overflow at four widths.
  await page.media("dark");
  for (const width of WIDTHS) {
    await page.viewport({ ...(width < 768 ? PHONE : DESKTOP), width });
    for (const route of ROUTES) {
      await page.goto(route.path);
      await overflow(page, `responsive ${width} ${route.path}`);
      if (width === 1440) await decimalFormat(page, `format ${route.path}`);
    }
  }
  notes.push(`responsive : aucun débordement vérifié à ${WIDTHS.join(", ")} px sur ${ROUTES.length} routes`);

  // 3. Keyboard on desktop.
  await page.viewport(DESKTOP);
  for (const path of ["/", "/decisions?id=d-1042", "/lab", "/audit"]) await keyboard(page, path);
  await palette(page);

  // 3 bis. Phone behaviours, both themes not needed (axe covered them): layout, cards, tabs, keyboard.
  await page.viewport(PHONE);
  await phone(page);

  // 4. Performance and console.
  await measurePerformance(page);
  for (const line of page.console) fail("console", line.slice(0, 200));

  // 5. Captures.
  if (capturesDir) await captures(page, capturesDir);
} catch (error) {
  if (!(error instanceof OperationalDone)) throw error;
} finally {
  // Results first, clean-up after: a clean-up that fails never hides them.
  for (const n of notes) console.log(`ok  ${n}`);
  for (const f of failures) console.log(`ÉCHEC  ${f}`);
  cdp.close();
  browser.child.kill();
  server?.child.kill();
  await sleep(300);
  try {
    rmSync(browser.profile, { recursive: true, force: true, maxRetries: 5 });
  } catch (error) {
    // On Windows the browser's own child processes can still hold its profile.
    console.log(`AVIS  profil temporaire du navigateur non supprimé (${error.code})`);
  }
}

console.log(
  `browser-check: ${failures.length ? `${failures.length} échec(s)` : "ok"} en ${Math.round((Date.now() - started) / 1000)} s`,
);
process.exit(failures.length ? 1 : 0);
