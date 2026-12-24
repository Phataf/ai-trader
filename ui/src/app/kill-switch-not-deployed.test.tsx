/**
 * Emergency stop not deployed (`tia.kill_switch_states` empty: nothing writes to it yet). In operational mode,
 * `/risk` and the health screens (`/` and `/system`) read it from `/risk` and `/integrity`. An absent state is
 * « Non déployée »: no level, never « Inactif », and the overview lists it among the problems to watch.
 * Responses are typed by the generated API types; their provenance is `SIMULATED` or null.
 */
import { screen, waitFor, within } from "@testing-library/react";
import type { IntegrityResponse, KillSwitchView, ResponseMeta, RiskResponse } from "@/api/generated";
import { mockDataSource } from "@/data/mockSource";
import { operationalDataSource } from "@/data/operationalSource";
import type { DataSource } from "@/data/source";
import * as f from "@/mocks/fixtures";
import { renderApp } from "@/test/render";

const META: ResponseMeta = {
  api_version: "v1",
  generated_at: "2026-12-21T07:00:00Z",
  database: "AVAILABLE",
  environment: "OPERATIONAL",
  read_only: true,
};

const NOT_DEPLOYED: KillSwitchView = {
  availability: "NOT_DEPLOYED",
  level: null,
  since: null,
  recorded_at: null,
  service_beat_at: null,
  source: { name: "tia.kill_switch_states", data_origin: null },
};

const LEVELS = ["Inactif", "Entrées suspendues", "Tout fermé et verrouillé"];

function risk(): RiskResponse {
  return {
    meta: META,
    mandates_availability: "NOT_DEPLOYED",
    mandates: [],
    kill_switch: NOT_DEPLOYED,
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

function integrity(): IntegrityResponse {
  return {
    meta: META,
    chains_availability: "NOT_DEPLOYED",
    chains: [],
    kill_switch: NOT_DEPLOYED,
    queues: {
      availability: "NOT_DEPLOYED",
      read_at: null,
      source: { name: "tia.queue_summary", data_origin: null },
      queues: [],
    },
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
  renderApp(url, operationalDataSource);
  await screen.findByRole("heading", { level: 1, name: title }, { timeout: 5000 });
  await waitFor(() => expect(document.querySelectorAll("[data-skeleton]")).toHaveLength(0), {
    timeout: 5000,
  });
  return screen.findByRole("region", { name: "Protections" }, { timeout: 5000 });
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("emergency stop not deployed", () => {
  it("/risk says « Non déployée », with no level and no « Inactif »", async () => {
    serve({ risk: risk() });
    const protections = await open("/risk", /Risques et incidents/);
    expect(await within(protections).findByText("Non déployée", {}, { timeout: 5000 })).toBeTruthy();
    for (const level of LEVELS) expect(protections.textContent).not.toContain(level);
    expect(within(protections).queryByRole("button")).toBeNull();
  });

  it("the overview says « Non déployée » and lists it among the problems to watch", async () => {
    serve({ integrity: integrity() });
    const protections = await open("/", /Vue d'ensemble/);
    expect(await within(protections).findByText("Non déployée", {}, { timeout: 5000 })).toBeTruthy();
    for (const level of LEVELS) expect(protections.textContent).not.toContain(level);
    const priorities = screen.getByRole("region", { name: "À surveiller en premier" });
    expect(await within(priorities).findByText(/État de l'arrêt d'urgence : Non déployée/)).toBeTruthy();
  });

  it("the overview screen fed with an emergency stop that has no state says « Non déployée », never « Inactif »", async () => {
    // The overview is unavailable in operational mode today. Were it wired to the API as is, an empty
    // `tia.kill_switch_states` must stay « Non déployée »: its domain type has to carry the availability.
    const withoutState = Object.assign({}, f.overview, {
      kill_switch: { availability: "NOT_DEPLOYED", level: null },
    });
    const source: DataSource = {
      ...mockDataSource,
      overview: () =>
        Promise.resolve({ data: withoutState, data_origin: "SIMULATED", as_of: f.MOCK_NOW, mock: true }),
    };
    renderApp("/", source);
    await screen.findByRole("heading", { level: 1, name: /Vue d'ensemble/ }, { timeout: 5000 });
    await waitFor(() => expect(document.querySelectorAll("[data-skeleton]")).toHaveLength(0), {
      timeout: 5000,
    });
    const main = screen.getByRole("main");
    expect((await within(main).findAllByText("Non déployée", {}, { timeout: 5000 })).length).toBeGreaterThan(
      0,
    );
    for (const level of LEVELS) expect(main.textContent).not.toContain(level);
  });

  it("/system says « Non déployée », with no level and no « Inactif »", async () => {
    serve({ integrity: integrity() });
    const protections = await open("/system", /Services et intégrité/);
    expect(await within(protections).findByText("Non déployée", {}, { timeout: 5000 })).toBeTruthy();
    for (const level of LEVELS) expect(protections.textContent).not.toContain(level);
  });
});
