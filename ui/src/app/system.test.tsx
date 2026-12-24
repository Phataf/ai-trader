/**
 * Raccordement progressif de l'interface (décision du propriétaire du 2026-12-17, 21:42) : pas de refonte.
 * 1. L'écran /system (Services et intégrité) lit en mode opérationnel les routes existantes /services et /integrity.
 * 2. Tant que D3 n'a pas qualifié les horloges, un bandeau « horloge non qualifiée » figure sur tout affichage en
 *    lecture seule ; aucune donnée n'y est présentée comme fraîche, et aucune action financière n'est possible.
 * Les réponses ci-dessous sont typées par les types générés de l'API ; leur provenance est `SIMULATED`.
 */
import { screen, waitFor, within } from "@testing-library/react";
import type { IntegrityResponse, ResponseMeta, ServicesResponse } from "@/api/generated";
import { operationalDataSource } from "@/data/operationalSource";
import { axeViolations } from "@/test/axe";
import { renderApp } from "@/test/render";

const AT = "2026-12-17T21:00:00Z";
const META: ResponseMeta = {
  api_version: "v1",
  generated_at: AT,
  database: "AVAILABLE",
  environment: "SIMULATION",
  read_only: true,
};

function services(): ServicesResponse {
  return {
    meta: META,
    stale_after_seconds: 120,
    services: ["tia_exec", "tia_control"].map((service) => ({
      service,
      availability: "AVAILABLE" as const,
      reported_status: "RUNNING" as const,
      heartbeat_at: "2026-12-17T20:59:30Z",
      heartbeat_age_seconds: 30,
      version: 3,
      source: { name: "tia.service_states", data_origin: null },
    })),
  };
}

function integrity(level = "NONE"): IntegrityResponse {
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
        head_recorded_at: "2026-12-17T20:58:00Z",
        source: { name: "tia.audit_events", data_origin: null },
      },
    ],
    kill_switch: {
      availability: "AVAILABLE",
      level,
      since: "2026-12-17T09:00:00Z",
      recorded_at: "2026-12-17T09:00:00Z",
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
          dead: 0,
          oldest_ready_at: "2026-12-17T20:58:00Z",
          lease_expired: false,
          max_attempts_seen: 1,
        },
      ],
    },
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

const healthy = (): Bodies => ({ services: services(), integrity: integrity() });

async function settle() {
  await waitFor(() => expect(document.querySelectorAll("[data-skeleton]")).toHaveLength(0), {
    timeout: 5000,
  });
}

async function system(clock?: "UNQUALIFIED" | "QUALIFIED") {
  const utils = renderApp("/system", operationalDataSource, clock);
  await screen.findByRole("heading", { level: 1, name: /Services et intégrité/ }, { timeout: 5000 });
  await settle();
  return utils;
}

/** Labels of financial or operational actions that no read-only display may offer live. */
const ACTION =
  /signer|envoyer|déclencher|acheter|vendre|clôturer|fermer|passer un ordre|retirer|déposer|transférer|pause|arrêt|réarmer/i;

function liveActions(): string[] {
  return screen
    .queryAllByRole("button")
    .filter((b) => ACTION.test(b.getAttribute("aria-label") ?? b.textContent ?? ""))
    .filter((b) => !(b as HTMLButtonElement).disabled && b.getAttribute("aria-disabled") !== "true")
    .map((b) => b.textContent ?? "");
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("/system in operational mode", () => {
  it("reads services and integrity from the local API, with their sources", async () => {
    serve(healthy());
    await system();
    const servicesRegion = await screen.findByRole("region", { name: "Services" }, { timeout: 5000 });
    expect(await within(servicesRegion).findAllByText("En marche", {}, { timeout: 5000 })).toHaveLength(2);
    expect(within(servicesRegion).getByText(/tia\.service_states/)).toBeTruthy();
    expect(
      within(screen.getByRole("region", { name: "Intégrité des journaux" })).getByText("Vérifiée"),
    ).toBeTruthy();
    expect(
      within(screen.getByRole("region", { name: "Files de messages" })).getByText("control.intents"),
    ).toBeTruthy();
    expect(within(screen.getByRole("region", { name: "Protections" })).getByText("Inactif")).toBeTruthy();
    expect(screen.queryByText(/Non disponible : aucune source opérationnelle/)).toBeNull();
    expect(screen.queryByText(/Maquette — données fictives/)).toBeNull();
  });

  it("reads only /services and /integrity for its content, never the accounts", async () => {
    const fetcher = serve(healthy());
    await system();
    await screen.findAllByText("En marche", {}, { timeout: 5000 });
    const paths = fetcher.mock.calls.map(([input]) => String(input).replace("/api/v1/", ""));
    expect(paths).toContain("services");
    expect(paths).toContain("integrity");
    expect(paths).not.toContain("accounts");
  });

  it("shows an unreachable API as unavailable in each section: no mock data, no zero, no table", async () => {
    serve({});
    await system();
    for (const name of ["Protections", "Services", "Intégrité des journaux", "Files de messages"]) {
      expect(
        await within(screen.getByRole("region", { name })).findByText(
          /API locale injoignable/,
          {},
          { timeout: 5000 },
        ),
      ).toBeTruthy();
    }
    expect(screen.queryByRole("table")).toBeNull();
    expect(screen.queryByText("En marche")).toBeNull();
    expect(screen.queryByText(/Maquette — données fictives/)).toBeNull();
  });

  it("puts an active emergency stop first, as a state without any command", async () => {
    serve({ ...healthy(), integrity: integrity("CLOSE_ALL_AND_LOCK") });
    await system();
    const priorities = await screen.findByRole(
      "region",
      { name: "À surveiller en premier" },
      { timeout: 5000 },
    );
    expect(await within(priorities).findByText(/Arrêt d'urgence/, {}, { timeout: 5000 })).toBeTruthy();
    expect(within(screen.getByRole("region", { name: "Protections" })).queryByRole("button")).toBeNull();
    expect(liveActions()).toEqual([]);
  });

  // Cas inverse du paramètre "/system" retiré de « separation of modes » (operational.test.tsx) : la route a
  // désormais une source opérationnelle, demandée par le propriétaire le 2026-12-17 à 21:42.
  it.each([
    ["API reachable", healthy()],
    ["API unreachable", {}],
  ])("never says « non disponible » and never shows mock content (%s)", async (_case, bodies) => {
    serve(bodies);
    await system();
    await screen.findByRole("region", { name: "Services" }, { timeout: 5000 });
    expect(screen.queryByText(/Non disponible : aucune source opérationnelle/)).toBeNull();
    expect(screen.queryByText(/Maquette — données fictives/)).toBeNull();
    expect(screen.queryByText("Points de contrôle")).toBeNull();
    expect(screen.queryByText("Connecteur MT5")).toBeNull();
  });

  it("has no detectable accessibility violation", async () => {
    serve(healthy());
    const { container } = await system();
    await screen.findAllByText("En marche", {}, { timeout: 5000 });
    expect(await axeViolations(container)).toEqual([]);
  }, 20_000);
});

describe("clock not qualified (D3 not done)", () => {
  it.each(["/", "/system", "/trading", "/audit"])("shows the banner on %s in mock mode", async (url) => {
    renderApp(url);
    const banner = await screen.findByRole("region", { name: "Horloge non qualifiée" }, { timeout: 5000 });
    expect(banner.textContent).toMatch(/D3/);
    expect(banner.textContent).toMatch(/jamais présentés comme frais/);
    expect(banner.textContent).toMatch(/Lecture seule : aucune action financière/);
  });

  it.each(["/", "/system"])(
    "shows the banner on %s in operational mode, even when the API is down",
    async (url) => {
      serve({});
      renderApp(url, operationalDataSource);
      expect(
        await screen.findByRole("region", { name: "Horloge non qualifiée" }, { timeout: 5000 }),
      ).toBeTruthy();
    },
  );

  it("never presents a read as fresh while the clock is not qualified", async () => {
    serve(healthy());
    await system();
    const servicesRegion = await screen.findByRole("region", { name: "Services" }, { timeout: 5000 });
    await within(servicesRegion).findAllByText("En marche", {}, { timeout: 5000 });
    expect(screen.queryByText("À jour")).toBeNull();
    expect(within(servicesRegion).getAllByText("Lue, horloge non qualifiée")).toHaveLength(2);
    for (const running of within(servicesRegion).getAllByText("En marche")) {
      expect(running.closest("[data-tone]")?.getAttribute("data-tone")).not.toBe("ok");
    }
  });

  it("offers no live financial action on the operational screens", async () => {
    serve(healthy());
    await system();
    await screen.findAllByText("En marche", {}, { timeout: 5000 });
    expect(liveActions()).toEqual([]);
  });

  it("drops the banner and shows freshness again once the clock is qualified", async () => {
    serve(healthy());
    await system("QUALIFIED");
    const servicesRegion = await screen.findByRole("region", { name: "Services" }, { timeout: 5000 });
    await within(servicesRegion).findAllByText("En marche", {}, { timeout: 5000 });
    expect(screen.queryByRole("region", { name: "Horloge non qualifiée" })).toBeNull();
    expect(within(servicesRegion).getAllByText("À jour")).toHaveLength(2);
  });
});
