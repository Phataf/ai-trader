/**
 * Sur une base de simulation, l'écran ne laisse pas croire autre chose que la vérité.
 * 1. Arrêt d'urgence : il vit dans un fichier que l'écran ne lit pas. Jamais « non déployé », jamais un niveau
 *    « inactif » ; la commande qui le dit est donnée. Un arrêt enregistré en base reste affiché. Hors simulation,
 *    rien ne change.
 * 2. Mandat de session : le compte « sim-sNN » est listé, marqué « SIMULÉ », à côté du mode signé. Un compte écarté
 *    ne se lit pas comme « aucun compte ».
 */
import { screen, waitFor, within } from "@testing-library/react";
import type {
  IntegrityResponse,
  KillSwitchView,
  MandateView,
  ResponseMeta,
  RiskResponse,
} from "@/api/generated";
import { operationalDataSource } from "@/data/operationalSource";
import { renderApp } from "@/test/render";

const META: ResponseMeta = {
  api_version: "v1",
  generated_at: "2026-12-24T14:00:00Z",
  database: "AVAILABLE",
  environment: "SIMULATION",
  read_only: true,
};
const OPERATIONAL: ResponseMeta = { ...META, environment: "OPERATIONAL" };

const ABSENT: KillSwitchView = {
  availability: "NOT_DEPLOYED",
  level: null,
  since: null,
  recorded_at: null,
  service_beat_at: null,
  source: { name: "tia.kill_switch_states", data_origin: null },
};

function recorded(level: string): KillSwitchView {
  return {
    ...ABSENT,
    availability: "AVAILABLE",
    level,
    since: "2026-12-24T13:00:00Z",
    recorded_at: "2026-12-24T13:00:00Z",
  };
}

const NOT_READ = "Non lu par cet écran";
const MAY_BE_ARMED = /peut être armé/;
const COMMAND = /uv run --no-sync traderia kill-switch status --simulation/;
const QUIET_WORDS = ["Non déployée", "Inactif", "Levé"];

function risk(meta: ResponseMeta, stop: KillSwitchView, mandates: MandateView[] = []): RiskResponse {
  return {
    meta,
    mandates_availability: mandates.length > 0 ? "AVAILABLE" : "NOT_DEPLOYED",
    mandates: mandates.map((v) => ({
      mandate_id: v.mandate_id,
      version: v.version,
      account_refs: v.account_refs,
      simulated_account_refs: v.simulated_account_refs,
      withheld_account_refs: v.withheld_account_refs,
      limits: [],
    })),
    kill_switch: stop,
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
      source: { name: "tia.document_registry_redacted", data_origin: null },
      consumption_source: { name: "tia.loss_budget_journal", data_origin: null },
    },
    incidents_availability: "NOT_DEPLOYED",
  };
}

function integrity(meta: ResponseMeta, stop: KillSwitchView): IntegrityResponse {
  return {
    meta,
    chains_availability: "NOT_DEPLOYED",
    chains: [],
    kill_switch: stop,
    queues: {
      availability: "NOT_DEPLOYED",
      read_at: null,
      source: { name: "tia.queue_summary", data_origin: null },
      queues: [],
    },
  };
}

function mandate(over: Partial<MandateView> = {}): MandateView {
  return {
    mandate_id: "sim-s01",
    version: 1,
    mode: "DEMO",
    status: "IN_FORCE",
    account_refs: [],
    simulated_account_refs: ["sim-s01"],
    withheld_account_refs: 0,
    valid_from: "2026-12-23T00:00:00Z",
    valid_until: "2026-12-31T00:00:00Z",
    issued_at: "2026-12-22T00:00:00Z",
    signed_at: "2026-12-22T10:00:00Z",
    received_at: "2026-12-23T00:00:00Z",
    effective_at: "2026-12-23T00:00:00Z",
    key_id: "owner-2026",
    envelope_sha256: "5".repeat(64),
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
    allowed_asset_classes: ["METAL"],
    allowed_approaches: ["DETERMINISTIC"],
    allowed_horizons: ["SCALP"],
    allowed_strategies: ["xau-orb"],
    allowed_symbols: [],
    ...over,
  };
}

function mandates(meta: ResponseMeta, view: MandateView) {
  return {
    meta,
    availability: "AVAILABLE",
    chain_state: "VERIFIED",
    records: 1,
    withheld_records: 0,
    unreadable_records: 0,
    mandates: [view],
    drafts_availability: "NOT_DEPLOYED",
    source: { name: "tia.document_registry_redacted", data_origin: null },
  };
}

function serve(bodies: Record<string, unknown>) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const path = String(input).replace("/api/v1/", "");
      if (!(path in bodies)) throw new TypeError("Failed to fetch");
      return new Response(JSON.stringify(bodies[path]), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }),
  );
}

async function open(url: string, title: RegExp) {
  renderApp(url, operationalDataSource);
  await screen.findByRole("heading", { level: 1, name: title }, { timeout: 5000 });
  await waitFor(() => expect(document.querySelectorAll("[data-skeleton]")).toHaveLength(0), {
    timeout: 5000,
  });
}

const region = (name: string) => screen.findByRole("region", { name }, { timeout: 5000 });

const PAGES = [
  ["/risk", /Risques et incidents/, "Protections"],
  ["/system", /Services et intégrité/, "Protections"],
  ["/", /Vue d'ensemble/, "Protections"],
  ["/incidents", /Incidents/, "Arrêt d'urgence"],
] as const;

async function stopRegion(
  url: string,
  title: RegExp,
  name: string,
  meta: ResponseMeta,
  stop: KillSwitchView,
) {
  serve({ risk: risk(meta, stop), integrity: integrity(meta, stop) });
  await open(url, title);
  return region(name);
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("emergency stop on a simulation base", () => {
  it.each(PAGES)("%s says the screen does not read it, and how to know", async (url, title, name) => {
    const block = await stopRegion(url, title, name, META, ABSENT);
    expect(await within(block).findByText(NOT_READ, {}, { timeout: 5000 })).toBeTruthy();
    expect(block.textContent).toMatch(MAY_BE_ARMED);
    expect(block.textContent).toMatch(COMMAND);
    for (const word of QUIET_WORDS) expect(block.textContent).not.toContain(word);
  });

  it.each(PAGES)("%s never says « Inactif » from a level of the base", async (url, title, name) => {
    const block = await stopRegion(url, title, name, META, recorded("NONE"));
    expect(await within(block).findByText(NOT_READ, {}, { timeout: 5000 })).toBeTruthy();
    for (const word of QUIET_WORDS) expect(block.textContent).not.toContain(word);
  });

  it.each(PAGES)("%s still shows a stop recorded in the base", async (url, title, name) => {
    const block = await stopRegion(url, title, name, META, recorded("PAUSE_ENTRIES"));
    expect(await within(block).findByText("Entrées suspendues", {}, { timeout: 5000 })).toBeTruthy();
    expect(block.textContent).toMatch(MAY_BE_ARMED);
  });

  it("the overview lists it among the problems to watch", async () => {
    await stopRegion("/", /Vue d'ensemble/, "Protections", META, ABSENT);
    const priorities = await region("À surveiller en premier");
    expect(priorities.textContent).toContain(
      "Arrêt d'urgence de la simulation : non lu par cet écran, il peut être armé",
    );
    expect(priorities.textContent).not.toContain("État de l'arrêt d'urgence");
  });

  it.each(PAGES)("%s changes nothing outside simulation", async (url, title, name) => {
    const block = await stopRegion(url, title, name, OPERATIONAL, ABSENT);
    expect(await within(block).findByText("Non déployée", {}, { timeout: 5000 })).toBeTruthy();
    expect(block.textContent).not.toContain(NOT_READ);
    expect(block.textContent).not.toMatch(COMMAND);
  });
});

describe("accounts of a session mandate", () => {
  async function card(meta: ResponseMeta, view: MandateView) {
    serve({ mandates: mandates(meta, view) });
    await open("/mandates", /Mandats et autorisations/);
    return screen.findByRole("article", { name: `${view.mandate_id} v1` }, { timeout: 5000 });
  }

  it("lists the session account, marked « SIMULÉ », beside the signed mode", async () => {
    const block = await card(META, mandate());
    expect(within(block).getByText("sim-s01")).toBeTruthy();
    expect(within(block).getByText("SIMULÉ")).toBeTruthy();
    expect(within(block).getByText("Démo")).toBeTruthy();
  });

  it("marks it on the risk screen too", async () => {
    serve({ risk: risk(META, ABSENT, [mandate()]) });
    await open("/risk", /Risques et incidents/);
    const table = await screen.findByRole("table", { name: /sim-s01 · v1/ }, { timeout: 5000 });
    const caption = table.querySelector("caption");
    expect(caption?.textContent).toContain("sim-s01SIMULÉ");
  });

  it("says an account is not shown instead of showing none", async () => {
    const view = mandate({ simulated_account_refs: [], withheld_account_refs: 1 });
    const block = await card(META, view);
    expect(within(block).getByText("1 compte non affiché")).toBeTruthy();
  });

  it("adds no mark to a demo account of an operational base", async () => {
    const view = mandate({ mandate_id: "m1-demo", account_refs: ["xm-demo-a"], simulated_account_refs: [] });
    const block = await card(OPERATIONAL, view);
    expect(within(block).getByText("xm-demo-a")).toBeTruthy();
    expect(block.textContent).not.toContain("SIMULÉ");
    expect(block.textContent).not.toContain("non affiché");
  });
});
