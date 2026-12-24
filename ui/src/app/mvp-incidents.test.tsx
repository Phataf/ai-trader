/**
 * Écran « Incidents » du MVP (/incidents), phase 1 : tests rouges, écrits avant l'écran.
 * 1. Lecture seule : aucun champ, formulaire, liste de choix, bouton ni lien dans le contenu de l'écran ; aucune
 *    commande d'arrêt d'urgence.
 * 2. Arrêt d'urgence (lu dans /risk) et arrêts de la boucle (lus dans /observation) : rien n'est recopié.
 * 3. Blocages durables (leur genre, jamais un motif libre), refus (moteur et règle), journal d'audit (jamais sa
 *    charge) : chaque section dit sa propre disponibilité ; chaque ligne affiche sa provenance.
 * 4. NOT_DEPLOYED par section : la section le dit, sans ligne ; échec de /incidents : « API locale injoignable ».
 * 5. En maquette : aucune requête, des lignes d'exemple marquées « maquette ».
 */
import { screen, waitFor, within } from "@testing-library/react";
import type { IncidentsResponse, ObservationResponse, ResponseMeta, RiskResponse } from "@/api/generated";
import { operationalDataSource } from "@/data/operationalSource";
import { axeViolations } from "@/test/axe";
import { renderApp } from "@/test/render";
import sample from "../../scripts/api-sample.json";

const META: ResponseMeta = {
  api_version: "v1",
  generated_at: "2026-12-08T07:00:00Z",
  database: "AVAILABLE",
  environment: "SIMULATION",
  read_only: true,
};
const RISK = sample.risk as unknown as RiskResponse;
const OBSERVATION = sample.observation as unknown as ObservationResponse;

function incidents(over: Partial<IncidentsResponse> = {}): IncidentsResponse {
  return {
    meta: META,
    blocks_availability: "AVAILABLE",
    blocks: [
      {
        account_ref: "xm-demo-a",
        kind: "LOSS_LOCK",
        posed_at: "2026-12-08T06:30:00Z",
        first_seq: 12,
        last_seq: 14,
        provenance: { origin: "SIMULATED", basis: "OWN" },
      },
    ],
    refusals_availability: "AVAILABLE",
    refusals: [
      {
        decided_at: "2026-12-08T06:50:01Z",
        engine: "COMPLIANCE",
        intent_id: "01890a5d-ac96-774b-bcce-b302099a8059",
        failed_rules: [{ rule_id: "news-blackout" }],
        provenance: { origin: "SIMULATED", basis: "INTENT" },
      },
    ],
    unrecorded_refusals: 0,
    lost_intents: 0,
    audit_availability: "AVAILABLE",
    audit: [
      {
        seq: 7,
        occurred_at: "2026-12-08T06:55:00Z",
        actor: "control",
        category: "KILL_SWITCH",
        action: "kill_switch.checked",
        subject_id: null,
        provenance: { origin: "UNKNOWN", basis: "UNKNOWN" },
      },
    ],
    ...over,
  };
}

const fetchMock = vi.fn();

function serve(routes: {
  incidents?: IncidentsResponse;
  risk?: RiskResponse;
  observation?: ObservationResponse;
}) {
  fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
    const path = String(input).replace("/api/v1/", "") as keyof typeof routes;
    const body = routes[path];
    if (body === undefined) throw new TypeError("Failed to fetch");
    return new Response(JSON.stringify(body), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  });
  vi.stubGlobal("fetch", fetchMock);
}

const ALL = { incidents: incidents(), risk: RISK, observation: OBSERVATION };

async function page(): Promise<HTMLElement> {
  renderApp("/incidents", operationalDataSource);
  await screen.findByRole("heading", { level: 1, name: "Incidents" }, { timeout: 5000 });
  await waitFor(() => expect(document.querySelectorAll("[data-skeleton]")).toHaveLength(0), {
    timeout: 5000,
  });
  return screen.getByRole("main");
}

async function section(name: string): Promise<HTMLElement> {
  await page();
  return screen.findByRole("region", { name }, { timeout: 5000 });
}

afterEach(() => {
  fetchMock.mockReset();
  vi.unstubAllGlobals();
});

describe("/incidents: read-only incidents", () => {
  it("has no input, form, select, text area, button or link in its content", async () => {
    serve(ALL);
    const blocks = await section("Blocages durables");
    await within(blocks).findByText("verrou de perte", {}, { timeout: 5000 });
    const main = screen.getByRole("main");
    expect(main.querySelectorAll("input, form, select, textarea, button, [role='button']")).toHaveLength(0);
    expect(main.querySelectorAll("[contenteditable], a[href]")).toHaveLength(0);
    expect(main.textContent).not.toMatch(/Déclencher/);
  });

  it("shows the emergency stop read from /risk, as a state", async () => {
    serve({ ...ALL, risk: { ...RISK, kill_switch: { ...RISK.kill_switch, level: "CLOSE_ALL_AND_LOCK" } } });
    const stop = await section("Arrêt d'urgence");
    expect(await within(stop).findByText("Tout fermé et verrouillé", {}, { timeout: 5000 })).toBeTruthy();
  });

  it("says the emergency stop is not deployed, with no level, when /risk has no state", async () => {
    serve({
      ...ALL,
      risk: {
        ...RISK,
        meta: { ...RISK.meta, environment: "OPERATIONAL" },
        kill_switch: {
          availability: "NOT_DEPLOYED",
          level: null,
          since: null,
          recorded_at: null,
          service_beat_at: null,
          source: RISK.kill_switch.source,
        },
      },
    });
    const stop = await section("Arrêt d'urgence");
    expect(await within(stop).findByText("Non déployée", {}, { timeout: 5000 })).toBeTruthy();
    for (const level of ["Inactif", "Entrées suspendues", "Tout fermé et verrouillé"]) {
      expect(stop.textContent).not.toContain(level);
    }
    expect(stop.querySelector("[data-provenance]")?.textContent).toBe("provenance inconnue");
  });

  it("shows the loop outcome read from /observation, with its provenance", async () => {
    serve(ALL);
    const loop = await section("Boucle d'observation");
    expect(await within(loop).findByText("terminé", {}, { timeout: 5000 })).toBeTruthy();
    expect(loop.querySelector("[data-provenance]")?.textContent).toBe("simulé");
  });

  it("shows a durable block by its kind only, with its provenance", async () => {
    serve(ALL);
    const blocks = await section("Blocages durables");
    const row = await waitFor(() => {
      const found = blocks.querySelector<HTMLElement>("[data-block]");
      if (!found) throw new Error("block not shown");
      return found;
    });
    expect(row.textContent).toContain("verrou de perte");
    expect(row.textContent).toContain("xm-demo-a");
    expect(row.querySelector("[data-provenance]")?.textContent).toBe("simulé");
  });

  it("shows a refusal with its engine, its rule and an inherited provenance", async () => {
    serve(ALL);
    const refusals = await section("Refus");
    const row = await waitFor(() => {
      const found = refusals.querySelector<HTMLElement>("[data-refusal]");
      if (!found) throw new Error("refusal not shown");
      return found;
    });
    expect(row.textContent).toContain("Compliance");
    expect(row.textContent).toContain("news-blackout");
    expect(row.querySelector("[data-provenance]")?.textContent).toBe("simulé (héritée de l'intention)");
  });

  it("shows the audit journal without any payload, its unknown provenance named", async () => {
    serve(ALL);
    const audit = await section("Journal d'audit");
    const row = await waitFor(() => {
      const found = audit.querySelector<HTMLElement>("[data-audit]");
      if (!found) throw new Error("audit entry not shown");
      return found;
    });
    expect(row.textContent).toContain("kill_switch.checked");
    expect(row.textContent).toContain("control");
    expect(row.querySelector("[data-provenance]")?.textContent).toBe("provenance inconnue");
    expect(audit.textContent).not.toMatch(/payload|charge utile|hash/i);
  });

  it("says each section that is not deployed, with no row", async () => {
    serve({
      ...ALL,
      incidents: incidents({
        blocks_availability: "NOT_DEPLOYED",
        blocks: [],
        refusals_availability: "NOT_DEPLOYED",
        refusals: [],
        audit_availability: "NOT_DEPLOYED",
        audit: [],
      }),
    });
    await page();
    for (const name of ["Blocages durables", "Refus", "Journal d'audit"]) {
      const region = await screen.findByRole("region", { name }, { timeout: 5000 });
      expect(await within(region).findByText(/Lecture non déployée/, {}, { timeout: 5000 })).toBeTruthy();
      expect(region.querySelectorAll("[data-block], [data-refusal], [data-audit]")).toHaveLength(0);
    }
  });

  it("says the local API is unreachable when /incidents fails, with no row", async () => {
    serve({ risk: RISK, observation: OBSERVATION });
    const main = await page();
    await within(main).findByText("API locale injoignable.", {}, { timeout: 5000 });
    expect(main.querySelectorAll("[data-block], [data-refusal], [data-audit]")).toHaveLength(0);
  });

  it("makes no request in the mock-up and marks its example rows", async () => {
    vi.stubGlobal("fetch", fetchMock);
    renderApp("/incidents");
    await screen.findByRole("heading", { level: 1, name: "Incidents" }, { timeout: 5000 });
    const main = screen.getByRole("main");
    await waitFor(() =>
      expect(main.querySelectorAll("[data-block], [data-refusal], [data-audit]").length).toBeGreaterThan(0),
    );
    expect(within(main).getAllByText(/maquette/i).length).toBeGreaterThan(0);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("has no axe violation", async () => {
    serve(ALL);
    const blocks = await section("Blocages durables");
    await within(blocks).findByText("verrou de perte", {}, { timeout: 5000 });
    expect(await axeViolations(document.body)).toEqual([]);
  });
});
