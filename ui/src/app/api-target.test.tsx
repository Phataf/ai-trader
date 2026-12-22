/**
 * The interface says at all times which local API it reads. A simulation API that does not answer with a simulation
 * database is called out: its screens must not be trusted as a simulation.
 */
import { screen } from "@testing-library/react";
import type { EnvironmentResponse } from "@/api/generated";
import { operationalDataSource } from "@/data/operationalSource";
import { renderApp } from "@/test/render";

function environment(kind: "SIMULATION" | "OPERATIONAL"): EnvironmentResponse {
  return {
    meta: {
      api_version: "v1",
      generated_at: "2026-12-08T06:00:00Z",
      database: "AVAILABLE",
      environment: kind,
      read_only: true,
    },
    environment: {
      availability: "AVAILABLE",
      kind,
      declared_at: "2026-12-07T09:00:00Z",
      expected_data_origin: kind === "SIMULATION" ? "SIMULATED" : "XM_DEMO",
      source: { name: "tia.environment", data_origin: null },
    },
  };
}

function serve(kind: "SIMULATION" | "OPERATIONAL" | null) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      if (kind === null || !String(input).endsWith("/environment")) throw new TypeError("Failed to fetch");
      return new Response(JSON.stringify(environment(kind)), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }),
  );
}

const SIMULATION = "API de simulation · port 8766";
const OWNER = "API du propriétaire · port 8765";
const MISMATCH = /ne lit pas une base de simulation/;
const OWNER_MISMATCH = /API du propriétaire.*lit une base de simulation/;

describe("which API is read", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.unstubAllEnvs();
  });

  it.each(["/", "/system", "/simulation", "/incidents"])("names the simulation API on %s", async (url) => {
    vi.stubEnv("VITE_API_TARGET", "simulation");
    serve("SIMULATION");
    renderApp(url, operationalDataSource);
    expect(await screen.findByText(SIMULATION, {}, { timeout: 5000 })).toBeTruthy();
    expect(screen.queryByText(OWNER)).toBeNull();
    expect(screen.queryByText(MISMATCH)).toBeNull();
  });

  it("names the owner API by default", async () => {
    serve(null);
    renderApp("/", operationalDataSource);
    expect(await screen.findByText(OWNER, {}, { timeout: 5000 })).toBeTruthy();
    expect(screen.queryByText(SIMULATION)).toBeNull();
  });

  it("keeps naming the API when it cannot be reached", async () => {
    vi.stubEnv("VITE_API_TARGET", "simulation");
    serve(null);
    renderApp("/", operationalDataSource);
    expect(await screen.findByText(SIMULATION, {}, { timeout: 5000 })).toBeTruthy();
    expect(screen.queryByText(MISMATCH)).toBeNull(); // nothing read: nothing claimed about the base
  });

  it("calls out a simulation API that reads another kind of base", async () => {
    vi.stubEnv("VITE_API_TARGET", "simulation");
    serve("OPERATIONAL");
    renderApp("/", operationalDataSource);
    expect(await screen.findByText(MISMATCH, {}, { timeout: 5000 })).toBeTruthy();
    expect(screen.getByText(SIMULATION)).toBeTruthy();
  });

  it("calls out the owner API when it reads a simulation base", async () => {
    serve("SIMULATION");
    renderApp("/", operationalDataSource);
    expect(await screen.findByText(OWNER_MISMATCH, {}, { timeout: 5000 })).toBeTruthy();
    expect(screen.getByText(OWNER)).toBeTruthy();
    expect(screen.queryByText(MISMATCH)).toBeNull();
  });

  it("calls out nothing when the owner API reads an operational base", async () => {
    serve("OPERATIONAL");
    renderApp("/", operationalDataSource);
    expect(await screen.findByText("Démo", {}, { timeout: 5000 })).toBeTruthy(); // the base has been read
    expect(screen.queryByText(OWNER_MISMATCH)).toBeNull();
    expect(screen.queryByText(MISMATCH)).toBeNull();
  });

  it("shows no API name in mock mode, which reads none", async () => {
    renderApp("/");
    await screen.findByRole("heading", { level: 1, name: /Vue d'ensemble/ }, { timeout: 5000 });
    expect(screen.queryByText(SIMULATION)).toBeNull();
    expect(screen.queryByText(OWNER)).toBeNull();
  });
});
