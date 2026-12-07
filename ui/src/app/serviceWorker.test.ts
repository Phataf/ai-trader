import { vi } from "vitest";
import source from "../../public/sw.js?raw";

/**
 * Executes the real service worker script against a fake worker scope and checks the caching policy decided by
 * the owner: static shell and hashed assets only; never the API, authenticated requests or non-GET requests.
 */
type Listener = (event: unknown) => void;
const ORIGIN = "http://127.0.0.1:4173";

function loadWorker() {
  const listeners: Record<string, Listener> = {};
  const scope = {
    addEventListener: (type: string, fn: Listener) => {
      listeners[type] = fn;
    },
    location: { origin: ORIGIN },
    skipWaiting: () => undefined,
    clients: { claim: () => undefined },
  };
  const caches = { match: vi.fn(async () => undefined), open: vi.fn(), keys: vi.fn(async () => []) };
  const fetchStub = vi.fn(async () => new Response("ok"));
  new Function("self", "caches", "fetch", source)(scope, caches, fetchStub);
  const fetchListener = listeners.fetch;
  if (!fetchListener) throw new Error("no fetch listener");
  return (
    path: string,
    init: { method?: string; headers?: Record<string, string>; mode?: string; origin?: string } = {},
  ) => {
    const respondWith = vi.fn();
    fetchListener({
      request: {
        url: `${init.origin ?? ORIGIN}${path}`,
        method: init.method ?? "GET",
        mode: init.mode ?? "cors",
        headers: new Headers(init.headers),
      },
      respondWith,
    });
    return respondWith.mock.calls.length > 0;
  };
}

describe("service worker caching policy", () => {
  const handled = loadWorker();

  it("serves hashed static assets and the shell", () => {
    expect(handled("/assets/index-abc123.js")).toBe(true);
    expect(handled("/manifest.webmanifest")).toBe(true);
    expect(handled("/decisions", { mode: "navigate" })).toBe(true);
  });

  it("never intercepts API, authenticated, non-GET or third-party requests", () => {
    expect(handled("/api/v1/positions")).toBe(false);
    expect(handled("/api/v1/positions", { mode: "navigate" })).toBe(false);
    expect(handled("/assets/x.js", { headers: { Authorization: "Bearer x" } })).toBe(false);
    expect(handled("/assets/x.js", { method: "POST" })).toBe(false);
    expect(handled("/assets/x.js", { origin: "https://cdn.example.com" })).toBe(false);
    expect(handled("/data.json")).toBe(false);
  });
});
