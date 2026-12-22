/**
 * Which local API the interface relays to: the owner's (8765, default) or the simulation one (8766). The choice is
 * explicit, and every other value is refused — never replaced by a default.
 */
import viteConfig from "../../vite.config";
import { apiTarget } from "./apiTarget";

type Resolved = { server?: { proxy?: Record<string, { target?: string }> }; define?: Record<string, string> };

function resolved(mode: string): Resolved {
  const config = viteConfig as unknown as (env: { mode: string; command: "serve" }) => Resolved;
  return config({ mode, command: "serve" });
}

describe("api target", () => {
  afterEach(() => vi.unstubAllEnvs());

  it("is the owner API by default, on 8765", () => {
    expect(apiTarget(undefined)).toEqual({ kind: "owner", port: 8765 });
    expect(apiTarget("8765")).toEqual({ kind: "owner", port: 8765 });
  });

  it("is the simulation API on 8766, only when asked", () => {
    expect(apiTarget("8766")).toEqual({ kind: "simulation", port: 8766 });
  });

  it.each(["", " 8766", "8766 ", "8767", "80", "5436", "08765", "8765.0", "simulation", "127.0.0.1:8766"])(
    "refuses %j",
    (value) => {
      expect(() => apiTarget(value)).toThrow(/8765 ou 8766/);
    },
  );

  it("relays /api to 8765 when nothing is set", () => {
    vi.stubEnv("TRADERIA_UI_API_PORT", undefined as unknown as string);
    const config = resolved("operational");
    expect(config.server?.proxy?.["/api"]?.target).toBe("http://127.0.0.1:8765");
    expect(config.define?.["import.meta.env.VITE_API_TARGET"]).toBe('"owner"');
  });

  it("relays /api to 8766 and says so when asked", () => {
    vi.stubEnv("TRADERIA_UI_API_PORT", "8766");
    const config = resolved("operational");
    expect(config.server?.proxy?.["/api"]?.target).toBe("http://127.0.0.1:8766");
    expect(config.define?.["import.meta.env.VITE_API_TARGET"]).toBe('"simulation"');
  });

  it("refuses to start on any other port", () => {
    vi.stubEnv("TRADERIA_UI_API_PORT", "8767");
    expect(() => resolved("operational")).toThrow(/8765 ou 8766/);
  });
});
