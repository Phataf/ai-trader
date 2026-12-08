/**
 * Operational mode (milestone 4.2): the overview reads the local API only. A failed or missing read is shown as
 * such — never mock data, never zero —, green only for a demonstrated state, priorities first, no command.
 * Responses below are typed by the generated API types; their provenance is `SIMULATED` (a simulation database).
 */
import { screen, waitFor, within } from "@testing-library/react";
import type {
  AccountsResponse,
  EnvironmentResponse,
  IntegrityResponse,
  ResponseMeta,
  ServicesResponse,
} from "@/api/generated";
import { operationalDataSource } from "@/data/operationalSource";
import { axeViolations } from "@/test/axe";
import { renderApp } from "@/test/render";

const AT = "2026-12-08T06:00:00Z";
const META: ResponseMeta = {
  api_version: "v1",
  generated_at: AT,
  database: "AVAILABLE",
  environment: "SIMULATION",
  read_only: true,
};
const SVC_SOURCE = { name: "tia.service_states", data_origin: null };

function environment(): EnvironmentResponse {
  return {
    meta: META,
    environment: {
      availability: "AVAILABLE",
      kind: "SIMULATION",
      declared_at: "2026-12-07T09:00:00Z",
      expected_data_origin: "SIMULATED",
      source: { name: "tia.environment", data_origin: null },
    },
  };
}

function services(overrides: Partial<ServicesResponse["services"][number]>[] = []): ServicesResponse {
  const base = ["tia_exec", "tia_control"].map((service) => ({
    service,
    availability: "AVAILABLE" as const,
    reported_status: "RUNNING" as const,
    heartbeat_at: "2026-12-08T05:59:30Z",
    heartbeat_age_seconds: 30,
    version: 3,
    source: SVC_SOURCE,
  }));
  return {
    meta: META,
    stale_after_seconds: 120,
    services: base.map((s, i) => ({ ...s, ...(overrides[i] ?? {}) })),
  };
}

function integrity(over: { dead?: number; level?: string } = {}): IntegrityResponse {
  return {
    meta: META,
    chains_availability: "AVAILABLE",
    chains: [
      {
        table: "audit_events",
        stream: "audit",
        availability: "AVAILABLE",
        state: "VERIFIED",
        records: 12,
        head_recorded_at: "2026-12-08T05:58:00Z",
        source: { name: "tia.audit_events", data_origin: null },
      },
    ],
    kill_switch: {
      availability: "AVAILABLE",
      level: over.level ?? "NONE",
      since: "2026-12-07T09:00:00Z",
      recorded_at: "2026-12-07T09:00:00Z",
      source: { name: "tia.kill_switch_states", data_origin: null },
    },
    queues: {
      availability: "AVAILABLE",
      read_at: AT,
      source: { name: "tia.queue_summary", data_origin: null },
      queues: [
        {
          queue: "control.intents",
          ready: 2,
          claimed: 1,
          dead: over.dead ?? 0,
          oldest_ready_at: "2026-12-08T05:58:00Z",
          lease_expired: false,
          max_attempts_seen: 1,
        },
      ],
    },
  };
}

function accounts(): AccountsResponse {
  return {
    meta: META,
    declared_availability: "AVAILABLE",
    stale_after_seconds: 300,
    accounts: [
      {
        account_ref: "xm-demo-a",
        declared: {
          account_ref: "xm-demo-a",
          approach: "DETERMINISTIC",
          account_type: "ULTRA_LOW_STANDARD",
          account_type_status: "DECLARED_BY_OWNER",
        },
        snapshot: {
          availability: "AVAILABLE",
          captured_at: "2026-12-08T05:59:00Z",
          server_time: "2026-12-08T07:59:00Z",
          age_seconds: 60,
          currency: "USD",
          balance: "100.00",
          equity: "100.00",
          margin: "0.00",
          free_margin: "100.00",
          margin_mode: "RETAIL_HEDGING",
          terminal_connected: true,
          trade_allowed: true,
          open_positions: 0,
          source: { name: "tia.account_snapshots", data_origin: "SIMULATED" },
        },
        server_clock: {
          availability: "UNKNOWN",
          measured_at: null,
          offset_seconds: null,
          source: { name: "tia.server_clock", data_origin: null },
        },
      },
    ],
  };
}

type Bodies = Record<string, unknown>;

function serve(bodies: Bodies) {
  const fetcher = vi.fn(async (input: RequestInfo | URL) => {
    const path = String(input).replace("/api/v1/", "");
    if (!(path in bodies)) throw new TypeError("Failed to fetch");
    return new Response(JSON.stringify(bodies[path]), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  });
  vi.stubGlobal("fetch", fetcher);
  return fetcher;
}

const healthy = (): Bodies => ({
  environment: environment(),
  services: services(),
  integrity: integrity(),
  accounts: accounts(),
});

async function overview() {
  renderApp("/", operationalDataSource);
  await screen.findByRole("heading", { level: 1, name: /Vue d'ensemble/ }, { timeout: 5000 });
  await waitFor(() => expect(document.querySelectorAll("[data-skeleton]")).toHaveLength(0), {
    timeout: 5000,
  });
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("operational overview", () => {
  it("shows an unreachable API as unavailable: no mock data, no zero, unknown environment", async () => {
    serve({});
    await overview();
    expect(await screen.findAllByText(/API locale injoignable/, {}, { timeout: 5000 })).not.toHaveLength(0);
    expect(screen.getAllByText(/ni maquette, ni zéro/).length).toBeGreaterThanOrEqual(4);
    expect(screen.queryByText(/Maquette — données fictives/)).toBeNull();
    expect(screen.queryByText(/Trader A/)).toBeNull();
    expect(screen.queryByRole("table")).toBeNull();
    expect(screen.getByText("Inconnu")).toBeTruthy(); // environment chip
    expect(screen.queryByText("En marche")).toBeNull();
  });

  it("shows real reads with their source, provenance and read instant", async () => {
    serve(healthy());
    await overview();
    await screen.findAllByText("En marche", {}, { timeout: 5000 });
    expect(screen.getAllByText("En marche")).toHaveLength(2);
    expect(screen.getByText("Vérifiée")).toBeTruthy();
    expect(screen.getAllByText(/ULTRA_LOW_STANDARD/).length).toBeGreaterThan(0);
    expect(screen.getByText(/déclaré par le propriétaire, non vérifié/)).toBeTruthy();
    expect(screen.getByText(/Aucun écart dans les données lues/)).toBeTruthy();
    expect(screen.getAllByText(/tia\.queue_summary/).length).toBeGreaterThan(0);
    expect(screen.getAllByText("Simulation").length).toBeGreaterThan(0); // chip from the database type
    expect(screen.queryByText(/Maquette — données fictives/)).toBeNull();
    // An unknown server clock stays unknown, never 0 s.
    const account = screen.getByRole("article", { name: "xm-demo-a" });
    expect(within(account).getAllByText("Inconnue").length).toBeGreaterThan(0);
    expect(within(account).queryByText("0 s")).toBeNull();
  });

  it("puts priorities before every other block, worst first", async () => {
    serve({
      ...healthy(),
      services: services([{ availability: "STALE" }]),
      integrity: integrity({ dead: 3, level: "PAUSE_ENTRIES" }),
    });
    await overview();
    const priorities = await screen.findByRole(
      "region",
      { name: "À surveiller en premier" },
      { timeout: 5000 },
    );
    await within(priorities).findByText(/Arrêt d'urgence actif : Entrées suspendues/);
    const items = within(priorities)
      .getAllByRole("listitem")
      .map((li) => li.textContent ?? "");
    expect(items[0]).toMatch(/Arrêt d'urgence actif/);
    expect(items.some((t) => /3 messages en lettres mortes/.test(t))).toBe(true);
    expect(items.some((t) => /Exécution et collecte : Périmée/.test(t))).toBe(true);
    const services_ = screen.getByRole("region", { name: "Services" });
    expect(priorities.compareDocumentPosition(services_) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("shows a missing queue view as not deployed, never as zero messages", async () => {
    const body = integrity();
    serve({
      ...healthy(),
      integrity: {
        ...body,
        queues: { ...body.queues, availability: "NOT_DEPLOYED", queues: [], read_at: null },
      },
    });
    await overview();
    const queues = await screen.findByRole("region", { name: "Files de messages" }, { timeout: 5000 });
    await within(queues).findByText("Non déployée");
    expect(within(queues).queryByRole("table")).toBeNull();
    expect(within(queues).queryByText(/Une file à zéro a été lue/)).toBeNull();
  });

  it("offers no emergency-stop command", async () => {
    serve(healthy());
    await overview();
    await screen.findAllByText("En marche", {}, { timeout: 5000 });
    const live = screen
      .queryAllByRole("button")
      .filter((b) => /arrêt d'urgence|déclencher/i.test(b.getAttribute("aria-label") ?? b.textContent ?? ""));
    expect(live).toEqual([]);
  });

  it("has no detectable accessibility violation", async () => {
    serve(healthy());
    const { container } = renderApp("/", operationalDataSource);
    await screen.findAllByText("En marche", {}, { timeout: 5000 });
    expect(await axeViolations(container)).toEqual([]);
  }, 20_000);
});

describe("separation of modes", () => {
  it.each([
    "/traders",
    "/trading",
    "/trading?tab=orders",
    "/decisions",
    "/conversation",
    "/lab",
    "/intelligence",
    "/models",
    "/costs",
    "/risk",
    "/mandates",
    "/audit",
    "/system",
  ])("says « non disponible » on %s, which has no operational source yet", async (url) => {
    serve(healthy());
    renderApp(url, operationalDataSource);
    const notes = await screen.findAllByText(
      /Non disponible : aucune source opérationnelle/,
      {},
      { timeout: 5000 },
    );
    expect(notes.length).toBeGreaterThan(0);
    expect(screen.queryByText(/Maquette — données fictives/)).toBeNull();
    expect(screen.queryByText(/Lecture impossible/)).toBeNull();
    // Fixture content never appears (static filter labels such as « Trader A » are not data).
    expect(document.body.textContent).not.toMatch(/d-1042|2\s?652|Fed : ton|ULTRA_LOW/);
  });

  it("never calls the API in mock mode", async () => {
    const fetcher = serve(healthy());
    renderApp("/");
    await screen.findByText(/Maquette — données fictives/, {}, { timeout: 5000 });
    expect(fetcher).not.toHaveBeenCalled();
  });
});
