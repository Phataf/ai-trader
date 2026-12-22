/**
 * /settings, « Source des données » : the environment is the one the API declares for its base, like the header. It is
 * never deduced from the port the interface relays to, and a type the API does not give stays « Inconnu ».
 */
import { screen, waitFor, within } from "@testing-library/react";
import type { DataOrigin, EnvironmentResponse, EnvironmentView } from "@/api/generated";
import { operationalDataSource } from "@/data/operationalSource";
import { renderApp } from "@/test/render";

function response(origin: DataOrigin | null): EnvironmentResponse {
  const view: EnvironmentView = {
    availability: origin === null ? "UNAVAILABLE" : "AVAILABLE",
    declared_at: null,
    expected_data_origin: origin,
    kind: null,
    source: { name: "tia.environment", data_origin: null },
  };
  return {
    meta: {
      api_version: "v1",
      generated_at: "2026-12-08T06:00:00Z",
      database: "AVAILABLE",
      environment: null,
      read_only: true,
    },
    environment: view,
  };
}

/** `null`: the API cannot be reached. */
function serve(body: EnvironmentResponse | null) {
  const fetcher = vi.fn(async (input: RequestInfo | URL) => {
    if (body === null || !String(input).endsWith("/environment")) throw new TypeError("Failed to fetch");
    return new Response(JSON.stringify(body), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  });
  vi.stubGlobal("fetch", fetcher);
  return fetcher;
}

async function shownEnvironment(expected: string) {
  renderApp("/settings", operationalDataSource);
  const heading = await screen.findByRole("heading", { name: "Source des données" }, { timeout: 5000 });
  const panel = heading.closest("section") as HTMLElement;
  const row = () => within(panel).getByText("Environnement").parentElement as HTMLElement;
  await waitFor(() => expect(within(row()).getByText(expected)).toBeTruthy(), { timeout: 5000 });
  return row;
}

describe("environment on /settings", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.unstubAllEnvs();
  });

  it.each([
    ["SIMULATED", "Simulation"],
    ["XM_DEMO", "Démo"],
  ] as const)("shows what the API declares (%s)", async (origin, label) => {
    serve(response(origin));
    await shownEnvironment(label);
  });

  it("does not deduce the environment from the relayed port", async () => {
    vi.stubEnv("VITE_API_TARGET", "simulation");
    serve(response("XM_DEMO"));
    await shownEnvironment("Démo");
  });

  it.each([
    ["no type given", response(null)],
    ["a type it does not know", response("EXTERNAL_HISTORICAL")],
    ["an unreachable API", null],
  ])("stays « Inconnu » with %s, whatever the port", async (_case, body) => {
    vi.stubEnv("VITE_API_TARGET", "simulation");
    const fetcher = serve(body);
    const row = await shownEnvironment("Inconnu");
    await waitFor(() => expect(fetcher).toHaveBeenCalled(), { timeout: 5000 });
    expect(within(row()).getByText("Inconnu")).toBeTruthy();
  });
});
