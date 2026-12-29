/**
 * Summary of the cycle on the fake broker, at the head of /simulation: red tests, written before the
 * component.
 * 1. Shown only for a chain read from a simulation database; it says « SIMULÉ », not the XM demo.
 * 2. It names the latest started session and never says that it runs.
 * 3. Heartbeat of the service per role, with the freshness the API states; none is « non enregistré ».
 * 4. A failed reading is « non lu »: never zero, never « aucune ».
 * 5. This screen reads no alert: it says so, and never « aucune alerte ».
 * 6. The six missing steps are named.
 */
import { screen, waitFor, within } from "@testing-library/react";
import type {
  ResponseMeta,
  ServiceSessionsResponse,
  ServiceSessionView,
  ServicesResponse,
  ServiceView,
  SimulationChainResponse,
  SimulationChainView,
} from "@/api/generated";
import { operationalDataSource } from "@/data/operationalSource";
import { axeViolations } from "@/test/axe";
import { renderApp } from "@/test/render";

const TITLE = "Cycle sur courtier factice — SIMULATION";
const META: ResponseMeta = {
  api_version: "v1",
  generated_at: "2026-12-27T12:00:00Z",
  database: "AVAILABLE",
  environment: "SIMULATION",
  read_only: true,
};

function intent(id: string, created_at: string): SimulationChainView {
  return {
    intent: {
      intent_id: id,
      created_at,
      symbol: "EURUSD",
      side: "BUY",
      order_type: "MARKET",
      strategy_id: "breakout-h1",
      provenance: { origin: "SIMULATED", basis: "OWN" },
    },
    risk: null,
    compliance: null,
    command: null,
    execution: null,
  };
}

function chains(over: Partial<SimulationChainResponse> = {}): SimulationChainResponse {
  return {
    meta: META,
    availability: "AVAILABLE",
    chains: [
      intent("0190a000-0000-7000-8000-000000000001", "2026-12-27T11:55:00Z"),
      intent("0190a000-0000-7000-8000-000000000002", "2026-12-27T11:40:00Z"),
    ],
    positions: [],
    lost_sessions: [],
    ...over,
  };
}

function session(account_ref: string, over: Partial<ServiceSessionView> = {}): ServiceSessionView {
  return {
    account_ref,
    data_origin: "SIMULATED",
    started_at: "2026-12-27T10:00:00Z",
    stop_requested_at: null,
    ended_at: null,
    end_kind: null,
    limits: null,
    limits_touched: null,
    ...over,
  };
}

function sessions(list: ServiceSessionView[]): ServiceSessionsResponse {
  return {
    meta: META,
    availability: "AVAILABLE",
    source: { name: "tia.audit_events", data_origin: "SIMULATED" },
    problem: null,
    sessions: list,
  };
}

function service(name: string, over: Partial<ServiceView> = {}): ServiceView {
  return {
    service: name,
    availability: "UNKNOWN",
    reported_status: null,
    heartbeat_at: null,
    heartbeat_age_seconds: null,
    version: null,
    source: { name: "tia.service_states", data_origin: null },
    ...over,
  };
}

function services(list: ServiceView[]): ServicesResponse {
  return { meta: META, services: list, stale_after_seconds: 60 };
}

const ALL_ROUTES = {
  "simulation-chain": chains(),
  "service-sessions": sessions([
    session("sim-s01", { ended_at: "2026-12-27T10:30:00Z", end_kind: "ORDINARY" }),
    // The latest one sits in the middle: taking the first or the last of the list must fail.
    session("sim-s02", { started_at: "2026-12-27T11:00:00Z" }),
    session("sim-s03", {
      started_at: "2026-12-27T09:00:00Z",
      ended_at: "2026-12-27T09:30:00Z",
      end_kind: "ORDINARY",
    }),
  ]),
  services: services([
    service("tia_control", {
      availability: "STALE",
      heartbeat_at: "2026-12-27T11:56:07Z",
      heartbeat_age_seconds: 233,
    }),
    service("tia_exec"),
  ]),
};

function serve(routes: Record<string, unknown>) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const path = String(input).replace("/api/v1/", "");
      if (!(path in routes)) throw new TypeError("Failed to fetch");
      return new Response(JSON.stringify(routes[path]), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }),
  );
}

async function page(): Promise<HTMLElement> {
  renderApp("/simulation", operationalDataSource);
  await screen.findByRole("heading", { level: 1, name: "Simulation" }, { timeout: 5000 });
  await waitFor(() => expect(document.querySelectorAll("[data-skeleton]")).toHaveLength(0), {
    timeout: 5000,
  });
  return screen.getByRole("main");
}

async function summary(): Promise<HTMLElement> {
  await page();
  const region = await screen.findByRole("region", { name: TITLE }, { timeout: 5000 });
  await waitFor(() => expect(region.textContent).not.toContain("lecture en cours"), { timeout: 5000 });
  return region;
}

function value(region: HTMLElement, label: string): string {
  const term = within(region).getByText(label, { selector: "dt" });
  return term.nextElementSibling?.textContent ?? "";
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("/simulation: summary of the cycle on the fake broker", () => {
  it("says it is simulated and is not the XM demo, with its source and last intent", async () => {
    serve(ALL_ROUTES);
    const region = await summary();
    expect(region.querySelector("[data-provenance]")?.textContent).toBe("SIMULÉ");
    expect(region.textContent).toContain("Ce n'est pas la démo XM.");
    expect(value(region, "Source")).toBe("journal de la base de simulation");
    expect(value(region, "Lu à")).toContain("12:00:00");
    expect(value(region, "Dernière intention lue")).toContain("11:55:00");
  });

  it("names the latest started session and never says that it runs", async () => {
    serve(ALL_ROUTES);
    const region = await summary();
    expect(value(region, "Dernière séance commencée")).toBe("sim-s02");
    expect(region.textContent).not.toMatch(/en marche|en cours/i);
  });

  it("shows the heartbeat of each service role with the freshness the API states", async () => {
    serve(ALL_ROUTES);
    const region = await summary();
    const control = value(region, "Dernier battement du service (tia_control)");
    expect(control).toContain("11:56:07");
    expect(control).toContain("Périmée");
    expect(value(region, "Dernier battement du service (tia_exec)")).toBe("non enregistré");
  });

  it("says unread when a reading fails, never zero and never « aucune »", async () => {
    serve({ "simulation-chain": chains({ chains: [] }) });
    const region = await summary();
    expect(value(region, "Dernière séance commencée")).toBe("non lue");
    expect(value(region, "Dernier battement du service (tia_control)")).toBe("non lu");
    expect(value(region, "Dernier battement du service (tia_exec)")).toBe("non lu");
    expect(value(region, "Dernière intention lue")).toBe("aucune dans cette lecture");
    expect(region.textContent).not.toMatch(/00:00:00|aucune alerte/i);
  });

  it("says this screen reads no alert, never that there is none", async () => {
    serve(ALL_ROUTES);
    const region = await summary();
    expect(region.textContent).toContain("Alertes : cet écran n'en lit aucune.");
    expect(region.textContent).not.toMatch(/aucune alerte/i);
  });

  it("names the six missing steps", async () => {
    serve(ALL_ROUTES);
    const region = await summary();
    const steps = within(region).getAllByRole("listitem");
    expect(steps.map((li) => li.textContent)).toEqual([
      "Plan de phase : non lu. La stratégie est déclarée dans un fichier d'essai.",
      "Pire prix : la règle n'est pas appelée.",
      "Envoi vers XM : aucun adaptateur branché ; rien ne part vers XM.",
      "Alerte jusqu'au téléphone : aucun programme ne lit le journal.",
      "Gardien : non demandé en simulation.",
      "Cause d'une fermeture (stop ou objectif) : en base, pas à cet écran.",
    ]);
  });

  it("is absent when the chain is not read from a simulation database", async () => {
    serve({ ...ALL_ROUTES, "simulation-chain": chains({ availability: "NOT_DEPLOYED", chains: [] }) });
    const main = await page();
    await within(main).findByText(/Lecture non déployée/, {}, { timeout: 5000 });
    expect(screen.queryByRole("region", { name: TITLE })).toBeNull();
  });

  it("is absent on an operational base", async () => {
    serve({ ...ALL_ROUTES, "simulation-chain": chains({ meta: { ...META, environment: "OPERATIONAL" } }) });
    const main = await page();
    await waitFor(() => expect(main.querySelectorAll("article[data-chain]")).toHaveLength(2), {
      timeout: 5000,
    });
    expect(screen.queryByRole("region", { name: TITLE })).toBeNull();
  });

  it("has no axe violation", async () => {
    serve(ALL_ROUTES);
    await summary();
    expect(await axeViolations(screen.getByRole("main"))).toEqual([]);
  });
});
