/**
 * Consultation des mandats et des risques en mode opérationnel (arbitrage de la coordination du 2026-12-18) :
 * /mandates lit /api/v1/mandates, /risk lit /api/v1/risk, rien d'autre. Un mandat réel n'est jamais « en vigueur »,
 * un mandat expiré est « expiré », un registre non démontré n'a aucun mandat en vigueur, une consommation non lue est
 * « non lue », jamais zéro. Brouillons et incidents : aucune source opérationnelle, dit explicitement.
 * Les réponses sont typées par les types générés de l'API ; provenance SIMULATED ou nulle.
 */
import { screen, waitFor, within } from "@testing-library/react";
import type {
  KillSwitchView,
  MandatesResponse,
  MandateView,
  ResponseMeta,
  RiskResponse,
} from "@/api/generated";
import { operationalDataSource } from "@/data/operationalSource";
import { axeViolations } from "@/test/axe";
import { renderApp } from "@/test/render";

const AT = "2026-12-18T08:00:00Z";
const META: ResponseMeta = {
  api_version: "v1",
  generated_at: AT,
  database: "AVAILABLE",
  environment: "SIMULATION",
  read_only: true,
};
const REGISTRY = { name: "tia.document_registry_redacted", data_origin: null };

function mandate(changes: Partial<MandateView> = {}): MandateView {
  return {
    mandate_id: "m1-demo",
    version: 1,
    mode: "DEMO",
    status: "IN_FORCE",
    account_refs: ["xm-demo-a"],
    simulated_account_refs: [],
    withheld_account_refs: 0,
    valid_from: "2026-12-10T00:00:00Z",
    valid_until: "2027-03-10T00:00:00Z",
    issued_at: "2026-12-09T00:00:00Z",
    signed_at: "2026-12-09T10:00:00Z",
    received_at: "2026-12-10T00:00:00Z",
    effective_at: "2026-12-10T00:00:00Z",
    key_id: "owner-2026",
    envelope_sha256: "e".repeat(64),
    limits: {
      risk_per_trade: "0.02",
      max_open_risk_multiple: "1.5",
      max_positions: 2,
      max_trades_per_day: 10,
      pause_after_consecutive_losses: 3,
      pause_minutes: 30,
      capital_floor: "10",
      max_margin_fraction: "0.5",
      max_spread_multiple: "2",
    },
    capital_reference: "100",
    loss_budget_total_usd: "100",
    loss_budget_per_cycle_usd: null,
    allowed_asset_classes: ["FX_MAJOR", "METAL"],
    allowed_approaches: ["DETERMINISTIC"],
    allowed_horizons: ["SCALP", "INTRADAY", "SWING"],
    allowed_strategies: ["xau-orb"],
    allowed_symbols: null,
    ...changes,
  };
}

function mandates(changes: Partial<MandatesResponse> = {}): MandatesResponse {
  return {
    meta: META,
    availability: "AVAILABLE",
    chain_state: "VERIFIED",
    records: 1,
    withheld_records: 0,
    unreadable_records: 0,
    mandates: [mandate()],
    drafts_availability: "NOT_DEPLOYED",
    source: REGISTRY,
    ...changes,
  };
}

const KILL: KillSwitchView = {
  availability: "AVAILABLE",
  level: "NONE",
  since: "2026-12-17T09:00:00Z",
  recorded_at: "2026-12-17T09:00:00Z",
  service_beat_at: null,
  source: { name: "tia.kill_switch_states", data_origin: null },
};

function risk(changes: Partial<RiskResponse> = {}): RiskResponse {
  return {
    meta: META,
    mandates_availability: "AVAILABLE",
    mandates: [
      {
        mandate_id: "m1-demo",
        version: 1,
        account_refs: ["xm-demo-a"],
        simulated_account_refs: [],
        withheld_account_refs: 0,
        limits: [
          {
            limit: "risk_per_trade",
            max: "0.02",
            unit: "FRACTION",
            used: null,
            used_availability: "NOT_DEPLOYED",
          },
          { limit: "max_positions", max: "2", unit: "COUNT", used: null, used_availability: "NOT_DEPLOYED" },
          {
            limit: "loss_budget_total_usd",
            max: "100",
            unit: "USD",
            used: null,
            used_availability: "NOT_DEPLOYED",
          },
        ],
      },
    ],
    kill_switch: KILL,
    global_budget: {
      availability: "NOT_DEPLOYED",
      budget_id: null,
      version: null,
      status: null,
      total_usd: null,
      valid_from: null,
      effective_at: null,
      consumed_usd: null,
      open_risk_usd: null,
      consumed_availability: "NOT_DEPLOYED",
      exhausted_at: null,
      source: REGISTRY,
      consumption_source: { name: "tia.loss_budget_journal", data_origin: null },
    },
    incidents_availability: "NOT_DEPLOYED",
    ...changes,
  };
}

function serve(bodies: Record<string, unknown>) {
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

async function open(url: string, title: RegExp) {
  const utils = renderApp(url, operationalDataSource);
  await screen.findByRole("heading", { level: 1, name: title }, { timeout: 5000 });
  await waitFor(() => expect(document.querySelectorAll("[data-skeleton]")).toHaveLength(0), {
    timeout: 5000,
  });
  return utils;
}

const ACTION = /signer|envoyer|déclencher|acheter|vendre|clôturer|fermer|retirer|déposer|transférer|réarmer/i;

function liveActions(): string[] {
  return screen
    .queryAllByRole("button")
    .filter((b) => ACTION.test(b.getAttribute("aria-label") ?? b.textContent ?? ""))
    .filter((b) => !(b as HTMLButtonElement).disabled && b.getAttribute("aria-disabled") !== "true")
    .map((b) => b.textContent ?? "");
}

const MOCK = /Maquette — données fictives|dr-12|INC-007/;

afterEach(() => {
  vi.unstubAllGlobals();
});

// Cas inverses des paramètres "/mandates" et "/risk" retirés de « separation of modes » (operational.test.tsx) : ces
// routes ont désormais une source opérationnelle (arbitrage de la coordination du 2026-12-18).
describe.each([
  ["/mandates", /Mandats et autorisations/, "Mandats signés", { mandates: mandates() }],
  ["/risk", /Risques et incidents/, "Utilisation des limites du mandat", { risk: risk() }],
] as const)("%s has an operational source", (url, title, region, bodies) => {
  it.each([
    ["API reachable", bodies],
    ["API unreachable", {}],
  ])("never says « non disponible » and never shows mock content (%s)", async (_case, served) => {
    serve(served);
    await open(url, title);
    await screen.findByRole("region", { name: region }, { timeout: 5000 });
    expect(screen.queryByText(/Non disponible : aucune source opérationnelle/)).toBeNull();
    expect(screen.queryByText(MOCK)).toBeNull();
  });
});

describe("/mandates in operational mode", () => {
  it("shows the signed mandates read from the registry, with their source and signature", async () => {
    const fetcher = serve({ mandates: mandates() });
    await open("/mandates", /Mandats et autorisations/);
    const panel = await screen.findByRole("region", { name: "Mandats signés" }, { timeout: 5000 });
    const card = await within(panel).findByRole("article", { name: "m1-demo v1" }, { timeout: 5000 });
    expect(within(card).getByText("En vigueur")).toBeTruthy();
    expect(within(card).getByText("xm-demo-a")).toBeTruthy();
    expect(within(card).getByText("owner-2026")).toBeTruthy();
    expect(within(card).getByText(/2,00 %/)).toBeTruthy();
    expect(within(panel).getByText(/tia\.document_registry_redacted/)).toBeTruthy();
    const paths = fetcher.mock.calls.map(([input]) => String(input).replace("/api/v1/", ""));
    expect(paths).toContain("mandates");
    expect(paths).not.toContain("risk");
    expect(paths).not.toContain("accounts");
    expect(screen.queryByText(/Non disponible : aucune source opérationnelle/)).toBeNull();
    expect(screen.queryByText(MOCK)).toBeNull();
  });

  it("says the drafts have no operational source, never an invented empty list", async () => {
    serve({ mandates: mandates() });
    await open("/mandates", /Mandats et autorisations/);
    const drafts = await screen.findByRole("region", { name: "Brouillons à signer" }, { timeout: 5000 });
    expect(within(drafts).getByText(/aucune source opérationnelle/i)).toBeTruthy();
    expect(within(drafts).queryByText("Aucun brouillon en attente.")).toBeNull();
  });

  it("never shows a real mandate in force, and shows an expired one as expired", async () => {
    serve({
      mandates: mandates({
        mandates: [
          mandate({ mandate_id: "m-real", mode: "REAL", status: "REAL_LOCKED", account_refs: [] }),
          mandate({ mandate_id: "m-old", status: "EXPIRED" }),
        ],
      }),
    });
    await open("/mandates", /Mandats et autorisations/);
    const real = await screen.findByRole("article", { name: "m-real v1" }, { timeout: 5000 });
    expect(within(real).getByText("Réel verrouillé")).toBeTruthy();
    expect(within(real).queryByText("En vigueur")).toBeNull();
    const old = screen.getByRole("article", { name: "m-old v1" });
    expect(within(old).getByText("Expiré")).toBeTruthy();
    expect(screen.queryByText("En vigueur")).toBeNull();
  });

  it("states a registry it cannot demonstrate, with the withheld and unreadable counts", async () => {
    serve({
      mandates: mandates({
        availability: "UNKNOWN",
        chain_state: "WITHHELD",
        records: 2,
        withheld_records: 1,
        mandates: [mandate({ status: "UNPROVEN" })],
      }),
    });
    await open("/mandates", /Mandats et autorisations/);
    const panel = await screen.findByRole("region", { name: "Mandats signés" }, { timeout: 5000 });
    expect(await within(panel).findByText(/1 enregistrement retenu/, {}, { timeout: 5000 })).toBeTruthy();
    expect(within(panel).getAllByText("Non démontré").length).toBeGreaterThan(0);
    expect(screen.queryByText("En vigueur")).toBeNull();
  });

  it("shows an unreachable API as unavailable, with no mandate and no mock content", async () => {
    serve({});
    await open("/mandates", /Mandats et autorisations/);
    const panel = await screen.findByRole("region", { name: "Mandats signés" }, { timeout: 5000 });
    expect(await within(panel).findByText(/API locale injoignable/, {}, { timeout: 5000 })).toBeTruthy();
    expect(screen.queryByRole("article")).toBeNull();
    expect(screen.queryByText(MOCK)).toBeNull();
  });

  it("offers no live action and has no detectable accessibility violation", async () => {
    serve({ mandates: mandates() });
    const { container } = await open("/mandates", /Mandats et autorisations/);
    await screen.findByRole("article", { name: "m1-demo v1" }, { timeout: 5000 });
    expect(liveActions()).toEqual([]);
    expect(await axeViolations(container)).toEqual([]);
  }, 20_000);
});

describe("/risk in operational mode", () => {
  it("shows the limits of mandates in force with a usage never read as « non lue », never zero", async () => {
    const fetcher = serve({ risk: risk() });
    await open("/risk", /Risques et incidents/);
    const limits = await screen.findByRole(
      "region",
      { name: "Utilisation des limites du mandat" },
      { timeout: 5000 },
    );
    const table = await within(limits).findByRole("table", {}, { timeout: 5000 });
    expect(within(table).getAllByText("Non lue")).toHaveLength(3);
    expect(within(table).getByText(/2,00 %/)).toBeTruthy();
    expect(within(table).queryByText(/^0$|^0,00/)).toBeNull();
    const paths = fetcher.mock.calls.map(([input]) => String(input).replace("/api/v1/", ""));
    expect(paths).toContain("risk");
    expect(paths).not.toContain("mandates");
    expect(screen.queryByText(/Non disponible : aucune source opérationnelle/)).toBeNull();
    expect(screen.queryByText(MOCK)).toBeNull();
  });

  it("shows the emergency stop as a state without any command", async () => {
    serve({ risk: risk({ kill_switch: { ...KILL, level: "CLOSE_ALL_AND_LOCK" } }) });
    await open("/risk", /Risques et incidents/);
    const protections = await screen.findByRole("region", { name: "Protections" }, { timeout: 5000 });
    expect(
      await within(protections).findByText("Tout fermé et verrouillé", {}, { timeout: 5000 }),
    ).toBeTruthy();
    expect(within(protections).queryByRole("button")).toBeNull();
    expect(liveActions()).toEqual([]);
  });

  it("states the global budget and its consumption only as read", async () => {
    serve({
      risk: risk({
        global_budget: {
          ...risk().global_budget,
          availability: "AVAILABLE",
          budget_id: "global-real",
          version: 1,
          status: "IN_FORCE",
          total_usd: "300",
          valid_from: "2026-12-10T00:00:00Z",
          effective_at: "2026-12-11T00:00:00Z",
          consumed_availability: "UNKNOWN",
        },
      }),
    });
    await open("/risk", /Risques et incidents/);
    const budget = await screen.findByRole(
      "region",
      { name: "Budget global de perte (réel)" },
      { timeout: 5000 },
    );
    expect(await within(budget).findByText("global-real", {}, { timeout: 5000 })).toBeTruthy();
    expect(within(budget).getByText(/300,00/)).toBeTruthy();
    expect(within(budget).getAllByText("Non lue").length).toBeGreaterThan(0);
  });

  it("says that incidents and an absent global budget have no source, never an empty list", async () => {
    serve({ risk: risk() });
    await open("/risk", /Risques et incidents/);
    const incidents = await screen.findByRole("region", { name: "Incidents" }, { timeout: 5000 });
    expect(within(incidents).getByText(/aucune source opérationnelle/i)).toBeTruthy();
    expect(within(incidents).queryByText("Aucun incident ouvert.")).toBeNull();
    const budget = screen.getByRole("region", { name: "Budget global de perte (réel)" });
    expect(within(budget).getByText(/Aucun budget global enregistré/)).toBeTruthy();
  });

  it("shows no limit at all when no mandate is demonstrated in force", async () => {
    serve({ risk: risk({ mandates_availability: "UNKNOWN", mandates: [] }) });
    await open("/risk", /Risques et incidents/);
    const limits = await screen.findByRole(
      "region",
      { name: "Utilisation des limites du mandat" },
      { timeout: 5000 },
    );
    expect(await within(limits).findByText(/non démontré/i, {}, { timeout: 5000 })).toBeTruthy();
    expect(within(limits).queryByRole("table")).toBeNull();
  });

  it("shows an unreachable API as unavailable in each section", async () => {
    serve({});
    await open("/risk", /Risques et incidents/);
    for (const name of [
      "Protections",
      "Utilisation des limites du mandat",
      "Budget global de perte (réel)",
    ]) {
      expect(
        await within(screen.getByRole("region", { name })).findByText(
          /API locale injoignable/,
          {},
          { timeout: 5000 },
        ),
      ).toBeTruthy();
    }
    expect(screen.queryByRole("table")).toBeNull();
    expect(screen.queryByText(MOCK)).toBeNull();
  });

  it("has no detectable accessibility violation", async () => {
    serve({ risk: risk() });
    const { container } = await open("/risk", /Risques et incidents/);
    await screen.findAllByText("Non lue", {}, { timeout: 5000 });
    expect(await axeViolations(container)).toEqual([]);
  }, 20_000);
});
