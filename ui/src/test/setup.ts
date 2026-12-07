/**
 * Test environment. jsdom has no layout, no canvas and no matchMedia: the few browser APIs the shell reads are
 * stubbed here, and the canvas chart library is replaced by an inert stub (its accessible summary, rendered by
 * our own component, stays under test).
 */
import { cleanup } from "@testing-library/react";
import { afterEach, vi } from "vitest";

afterEach(() => {
  cleanup();
  window.localStorage.clear();
});

if (!window.matchMedia) {
  window.matchMedia = (query: string) =>
    ({
      matches: false,
      media: query,
      onchange: null,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
      addListener: () => undefined,
      removeListener: () => undefined,
      dispatchEvent: () => false,
    }) as MediaQueryList;
}

class ResizeObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
}
globalThis.ResizeObserver ??= ResizeObserverStub as unknown as typeof ResizeObserver;

Element.prototype.scrollIntoView ??= () => undefined;
window.scrollTo = () => undefined;
// axe-core probes canvas for icon fonts; jsdom has none and would log on every probe.
HTMLCanvasElement.prototype.getContext = (() => null) as typeof HTMLCanvasElement.prototype.getContext;

/** Any property read or call returns the stub itself: enough for an imperative chart API that draws nothing. */
const inert: unknown = new Proxy(() => undefined, {
  get: (_target, key) => (key === "then" ? undefined : inert),
  apply: () => inert,
});

vi.mock("lightweight-charts", () => ({
  createChart: inert,
  CandlestickSeries: inert,
  LineSeries: inert,
  ColorType: inert,
  CrosshairMode: inert,
  LineStyle: inert,
}));
