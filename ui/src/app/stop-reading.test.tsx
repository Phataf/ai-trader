/**
 * L'arrêt d'urgence lu en base : un arrêt actif ancien reste montré, avec sa mention ; « Inactif » n'apparaît en
 * simulation qu'avec l'heure qui le confirme ; « confirmé à » ne se dit jamais d'un arrêt ancien.
 */
import { screen, waitFor, within } from "@testing-library/react";
import type { IntegrityResponse, KillSwitchView, ResponseMeta, RiskResponse } from "@/api/generated";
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
const METAS = [
  ["simulation", META],
  ["operational", OPERATIONAL],
] as const;

const NOT_READ = "Non lu par cet écran";
const CONFIRMED = "Confirmé à";
const LAST_SIGN = "Dernier signe du service";

function stop(over: Partial<KillSwitchView>): KillSwitchView {
  return {
    availability: "AVAILABLE",
    level: "PAUSE_ENTRIES",
    since: "2026-12-24T13:00:00Z",
    recorded_at: "2026-12-24T13:00:00Z",
    service_beat_at: "2026-12-24T13:59:55Z",
    source: { name: "tia.kill_switch_states", data_origin: null },
    ...over,
  };
}

const OLD = stop({ availability: "STALE", service_beat_at: "2026-12-24T13:20:00Z" });
const UNCONFIRMED = stop({ availability: "UNKNOWN", level: null, since: null, recorded_at: null });

function risk(meta: ResponseMeta, kill_switch: KillSwitchView): RiskResponse {
  return {
    meta,
    mandates_availability: "NOT_DEPLOYED",
    mandates: [],
    kill_switch,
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

function integrity(meta: ResponseMeta, kill_switch: KillSwitchView): IntegrityResponse {
  return {
    meta,
    chains_availability: "NOT_DEPLOYED",
    chains: [],
    kill_switch,
    queues: {
      availability: "NOT_DEPLOYED",
      read_at: null,
      source: { name: "tia.queue_summary", data_origin: null },
      queues: [],
    },
  };
}

type Page = [url: string, title: RegExp, stopPanel: string];

const OVERVIEW: Page = ["/", /Vue d'ensemble/, "Protections"];
const PAGES: Page[] = [
  ["/risk", /Risques et incidents/, "Protections"],
  ["/system", /Services et intégrité/, "Protections"],
  OVERVIEW,
  ["/incidents", /Incidents/, "Arrêt d'urgence"],
];

const region = (name: string) => screen.findByRole("region", { name }, { timeout: 5000 });

async function stopRegion(page: Page, meta: ResponseMeta, view: KillSwitchView) {
  const [url, title, name] = page;
  const bodies: Record<string, unknown> = { risk: risk(meta, view), integrity: integrity(meta, view) };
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
  renderApp(url, operationalDataSource);
  await screen.findByRole("heading", { level: 1, name: title }, { timeout: 5000 });
  await waitFor(() => expect(document.querySelectorAll("[data-skeleton]")).toHaveLength(0), {
    timeout: 5000,
  });
  return region(name);
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe.each(METAS)("emergency stop read from a %s base", (_, meta) => {
  it.each(PAGES)("%s keeps an old active stop, marked old", async (...page) => {
    const block = await stopRegion(page, meta, OLD);
    expect(await within(block).findByText("Entrées suspendues", {}, { timeout: 5000 })).toBeTruthy();
    expect(block.textContent).toContain("Périmée");
    expect(block.textContent).toContain(LAST_SIGN);
    expect(block.textContent).not.toContain(CONFIRMED);
    expect(block.textContent).not.toContain(NOT_READ);
  });

  it.each(PAGES)("%s says when an active stop was last confirmed", async (...page) => {
    const block = await stopRegion(page, meta, stop({}));
    expect(await within(block).findByText("Entrées suspendues", {}, { timeout: 5000 })).toBeTruthy();
    expect(block.textContent).toContain(CONFIRMED);
    expect(block.textContent).not.toContain(LAST_SIGN);
  });

  it.each(PAGES)("%s shows « Inactif » with the time that confirms it", async (...page) => {
    const block = await stopRegion(page, meta, stop({ level: "NONE" }));
    expect(await within(block).findByText("Inactif", {}, { timeout: 5000 })).toBeTruthy();
    expect(block.textContent).toContain(CONFIRMED);
    expect(block.textContent).not.toContain(NOT_READ);
  });

  it.each(PAGES)("%s gives no level and no confirmation when none is confirmed", async (...page) => {
    const block = await stopRegion(page, meta, UNCONFIRMED);
    const said = meta.environment === "SIMULATION" ? NOT_READ : "Inconnue";
    expect(await within(block).findByText(said, {}, { timeout: 5000 })).toBeTruthy();
    expect(block.textContent).not.toContain("Inactif");
    expect(block.textContent).not.toContain(CONFIRMED);
  });
});

describe("overview priorities", () => {
  it.each(METAS)("list an old active stop as active on a %s base", async (_, meta) => {
    await stopRegion(OVERVIEW, meta, OLD);
    const priorities = await region("À surveiller en premier");
    expect(priorities.textContent).toContain("Arrêt d'urgence actif : Entrées suspendues");
    expect(priorities.textContent).toContain("périmée");
  });
});
