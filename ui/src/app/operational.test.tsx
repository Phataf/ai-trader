/**
 * Operational mode (milestone 4.2): the overview reads the local API only. A failed or missing read is shown as
 * such — never mock data, never zero —, green only for a demonstrated state, priorities first, no command.
 * Responses below are typed by the generated API types; their provenance is `SIMULATED` (a simulation database).
 */
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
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
    meta: { ...META, environment: "OPERATIONAL" },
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
      service_beat_at: null,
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
          source: { name: "tia.account_snapshot_latest", data_origin: "SIMULATED" },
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
    // One banner in the priorities instead of four identical lines…
    const priorities = screen.getByRole("region", { name: "À surveiller en premier" });
    expect(within(priorities).getAllByRole("listitem")).toHaveLength(1);
    expect(within(priorities).getByRole("alert").textContent).toMatch(/Aucune des quatre lectures/);
    expect(screen.getAllByText(/ni par zéro/)).toHaveLength(1);
    expect(screen.queryByText(/Lecture impossible/)).toBeNull();
    // …while every section keeps its own unavailable state.
    for (const name of [
      "Protections",
      "Environnement",
      "Services",
      "Intégrité des journaux",
      "Files de messages",
    ]) {
      expect(within(screen.getByRole("region", { name })).getByText(/API locale injoignable/)).toBeTruthy();
    }
    expect(
      within(screen.getByRole("region", { name: "Comptes de démo" })).getByText(/API locale injoignable/),
    ).toBeTruthy();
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

  it("shows a stale balance with its value, its provenance and the configured threshold, never zero", async () => {
    const base = accounts();
    const [a] = base.accounts;
    if (a === undefined) throw new Error("fixture without account");
    serve({
      ...healthy(),
      accounts: {
        ...base,
        stale_after_seconds: 600, // H-UI-SNAPSHOT-STALE, read from config/ui/freshness.yaml by the API
        accounts: [
          { ...a, snapshot: { ...a.snapshot, availability: "STALE", age_seconds: 900 } },
          {
            ...a,
            account_ref: "xm-demo-b",
            declared: null,
            snapshot: { ...a.snapshot, availability: "UNKNOWN", balance: null, equity: null },
          },
        ],
      },
    });
    await overview();
    const stale = await screen.findByRole("article", { name: "xm-demo-a" }, { timeout: 5000 });
    expect(within(stale).getByText("Périmée")).toBeTruthy();
    expect(within(stale).getAllByText(/^100[,.]00$/).length).toBeGreaterThan(0); // the last value, marked stale
    expect(within(stale).getByText("SIM")).toBeTruthy(); // SIMULATED stays labelled
    expect(screen.getByText(/Périmé au-delà de 600 s\./)).toBeTruthy();
    expect(screen.queryByText(/Périmé au-delà de 300 s/)).toBeNull();
    const unknown = screen.getByRole("article", { name: "xm-demo-b" });
    expect(within(unknown).getAllByText("Inconnue").length).toBeGreaterThan(0);
    expect(within(unknown).queryByText(/^0([,.]00)?$/)).toBeNull();
    expect(within(unknown).queryByText(/^100[,.]00$/)).toBeNull(); // no amount for an unknown snapshot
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

  it("keeps a partial failure per section, with its own alert", async () => {
    const bodies = healthy();
    delete bodies.services;
    serve(bodies);
    await overview();
    const services_ = await screen.findByRole("region", { name: "Services" }, { timeout: 5000 });
    expect(within(services_).getByRole("alert").textContent).toMatch(/ni maquette, ni zéro/);
    expect(screen.getByText(/Lecture impossible : Services/)).toBeTruthy();
    expect(screen.queryByText(/Aucune des quatre lectures/)).toBeNull();
  });

  it("names services that are not deployed, in one priority line, never as running or stopped", async () => {
    const body = services([{}, { availability: "NOT_DEPLOYED", reported_status: null, heartbeat_at: null }]);
    const absent = body.services.at(1);
    if (absent) body.services.push({ ...absent, service: "tia_models" });
    serve({ ...healthy(), services: body });
    await overview();
    const priorities = await screen.findByRole(
      "region",
      { name: "À surveiller en premier" },
      { timeout: 5000 },
    );
    const line = await within(priorities).findByText(/Services non déployés/);
    expect(line.textContent).toMatch(/Contrôle, Passerelle de modèles/);
    expect(within(priorities).getAllByRole("listitem")).toHaveLength(1);
    expect(within(screen.getByRole("region", { name: "Services" })).getAllByText("En marche")).toHaveLength(
      1,
    );
  });

  it("shows a chain too long to check as not demonstrated, never as verified", async () => {
    const body = integrity();
    const [chain] = body.chains;
    if (!chain) throw new Error("sample without chain");
    serve({ ...healthy(), integrity: { ...body, chains: [{ ...chain, state: "TOO_LONG" }] } });
    await overview();
    const chains = await screen.findByRole("region", { name: "Intégrité des journaux" }, { timeout: 5000 });
    await within(chains).findByText("Trop longue : non démontrée");
    expect(within(chains).queryByText("Vérifiée")).toBeNull();
    const priorities = screen.getByRole("region", { name: "À surveiller en premier" });
    expect(within(priorities).getByText(/Chaîne tia\.audit_events non démontrée/)).toBeTruthy();
  });

  it("shows a withheld or broken chain by its own state, as the API sends it", async () => {
    const body = integrity();
    const [chain] = body.chains;
    if (!chain) throw new Error("sample without chain");
    serve({
      ...healthy(),
      integrity: {
        ...body,
        chains: [
          { ...chain, table: "document_registry", availability: "UNKNOWN", state: "WITHHELD" },
          { ...chain, availability: "UNKNOWN", state: "BROKEN" },
        ],
      },
    });
    await overview();
    const chains = await screen.findByRole("region", { name: "Intégrité des journaux" }, { timeout: 5000 });
    await within(chains).findByText("Contenu inattendu retenu : non démontrée");
    expect(within(chains).getByText("Rompue")).toBeTruthy();
    expect(within(chains).queryByText("Vérifiée")).toBeNull();
    const priorities = screen.getByRole("region", { name: "À surveiller en premier" });
    expect(within(priorities).getByText(/document inattendu est retenu/)).toBeTruthy();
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

describe("operational overview on a phone", () => {
  beforeEach(() => {
    vi.spyOn(window, "matchMedia").mockImplementation(
      (query: string) =>
        ({
          matches: query.includes("max-width: 767px") || query.includes("max-width: 720px"),
          media: query,
          onchange: null,
          addEventListener: () => undefined,
          removeEventListener: () => undefined,
          addListener: () => undefined,
          removeListener: () => undefined,
          dispatchEvent: () => false,
        }) as MediaQueryList,
    );
  });
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("folds quiet sections to a one-line state and keeps protections open", async () => {
    serve(healthy());
    await overview();
    const services_ = await screen.findByRole("region", { name: "Services" }, { timeout: 5000 });
    const toggle = await within(services_).findByRole("button", { name: "Services" });
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(within(services_).getByText("2 en marche sur 2")).toBeTruthy();
    expect(
      within(screen.getByRole("region", { name: "Files de messages" })).getByText(
        "2 prêts · 0 en lettres mortes",
      ),
    ).toBeTruthy();
    expect(
      within(screen.getByRole("region", { name: "Intégrité des journaux" })).getByText("1 vérifiée sur 1"),
    ).toBeTruthy();
    expect(
      within(screen.getByRole("region", { name: "Comptes de démo" })).getByText(
        "1 photographie lue sur 1, horloge non qualifiée",
      ),
    ).toBeTruthy();
    const protections = screen.getByRole("region", { name: "Protections" });
    expect(within(protections).queryByRole("button")).toBeNull();
    expect(within(protections).getByText("Inactif")).toBeTruthy();
    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    expect(within(services_).getAllByText("En marche")).toHaveLength(2);
  });

  it("opens a section that needs a look", async () => {
    serve({ ...healthy(), integrity: integrity({ dead: 3 }) });
    await overview();
    const queues = await screen.findByRole("region", { name: "Files de messages" }, { timeout: 5000 });
    await waitFor(() =>
      expect(
        within(queues).getByRole("button", { name: "Files de messages" }).getAttribute("aria-expanded"),
      ).toBe("true"),
    );
    expect(within(queues).getByText("control.intents")).toBeTruthy();
    const chains = screen.getByRole("region", { name: "Intégrité des journaux" });
    expect(within(chains).getByRole("button").getAttribute("aria-expanded")).toBe("false");
  });

  it("has no detectable accessibility violation when folded", async () => {
    serve(healthy());
    const { container } = renderApp("/", operationalDataSource);
    await screen.findByText("2 en marche sur 2", {}, { timeout: 5000 });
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
    "/audit",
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
