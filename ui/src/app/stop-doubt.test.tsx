/**
 * Arrêt en retard (D6) : sur une base d'exploitation, un état que le service de contrôle ne confirme pas peut être en
 * retard sur l'arrêt réel, et l'écran le dit. Les cas sans la phrase sont des essais de garde.
 */
import { screen, waitFor, within } from "@testing-library/react";
import type { IntegrityResponse, KillSwitchView, ResponseMeta, RiskResponse } from "@/api/generated";
import { operationalDataSource } from "@/data/operationalSource";
import { renderApp } from "@/test/render";

const OPERATIONAL: ResponseMeta = {
  api_version: "v1",
  generated_at: "2026-12-26T14:00:00Z",
  database: "AVAILABLE",
  environment: "OPERATIONAL",
  read_only: true,
};
const SIMULATION: ResponseMeta = { ...OPERATIONAL, environment: "SIMULATION" };

const DOUBT =
  "Le service de contrôle ne confirme pas cet état : l'arrêt d'urgence réel peut être différent.";

function stop(over: Partial<KillSwitchView>): KillSwitchView {
  return {
    availability: "AVAILABLE",
    level: "PAUSE_ENTRIES",
    since: "2026-12-26T13:00:00Z",
    recorded_at: "2026-12-26T13:00:00Z",
    service_beat_at: "2026-12-26T13:59:55Z",
    source: { name: "tia.kill_switch_states", data_origin: null },
    ...over,
  };
}

const UNKNOWN = { availability: "UNKNOWN", level: null, since: null, recorded_at: null } as const;
const DOUBTED = [
  ["an old active stop", stop({ availability: "STALE", service_beat_at: "2026-12-26T13:20:00Z" })],
  ["an unconfirmed stop", stop(UNKNOWN)],
] as const;
const CONFIRMED_OR_ABSENT = [
  ["a confirmed active stop", stop({})],
  ["a confirmed « no stop »", stop({ level: "NONE" })],
  ["no state at all", stop({ ...UNKNOWN, availability: "NOT_DEPLOYED", service_beat_at: null })],
] as const;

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

const PAGES: [url: string, title: RegExp, stopPanel: string][] = [
  ["/", /Vue d'ensemble/, "Protections"],
  ["/risk", /Risques et incidents/, "Protections"],
  ["/system", /Services et intégrité/, "Protections"],
  ["/incidents", /Incidents/, "Arrêt d'urgence"],
];

async function stopRegion(page: (typeof PAGES)[number], meta: ResponseMeta, view: KillSwitchView) {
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
  return screen.findByRole("region", { name }, { timeout: 5000 });
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe.each(PAGES)("%s", (...page) => {
  it.each(DOUBTED)("says the real stop may differ for %s", async (_, view) => {
    const block = await stopRegion(page, OPERATIONAL, view);
    expect(await within(block).findByText(DOUBT, {}, { timeout: 5000 })).toBeTruthy();
  });

  it.each(CONFIRMED_OR_ABSENT)("guard: casts no doubt on %s", async (_, view) => {
    const block = await stopRegion(page, OPERATIONAL, view);
    expect(block.textContent).not.toContain(DOUBT);
  });

  it.each(DOUBTED)("guard: leaves a simulation base to its own note for %s", async (_, view) => {
    const block = await stopRegion(page, SIMULATION, view);
    expect(block.textContent).not.toContain(DOUBT);
  });
});
