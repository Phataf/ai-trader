/**
 * Deux libellés trompeurs constatés sur la première simulation (23/12).
 * 1. Une exécution REJECTED ne dit pas que le courtier a répondu : le refus peut précéder tout envoi.
 * 2. « Positions et trades ne sont pas lus » ne s'écrit que si aucune source ne les donne.
 */
import { screen, waitFor, within } from "@testing-library/react";
import type {
  Availability,
  LimitUsageView,
  ResponseMeta,
  RiskResponse,
  SimulationChainResponse,
} from "@/api/generated";
import { operationalDataSource } from "@/data/operationalSource";
import { renderApp } from "@/test/render";

const AT = "2026-12-08T07:00:00Z";
const META: ResponseMeta = {
  api_version: "v1",
  generated_at: AT,
  database: "AVAILABLE",
  environment: "SIMULATION",
  read_only: true,
};
const OWN = { origin: "SIMULATED", basis: "OWN" } as const;
const INTENT = { origin: "SIMULATED", basis: "INTENT" } as const;

// Refus avant envoi : le courtier n'a rien répondu, aucun code n'est rendu.
const NEVER_SENT: SimulationChainResponse = {
  meta: META,
  availability: "AVAILABLE",
  positions: [],
  lost_sessions: [],
  chains: [
    {
      intent: {
        intent_id: "01890a5d-ac96-774b-bcce-b302099a8057",
        created_at: "2026-12-08T06:40:00Z",
        symbol: "EURUSD",
        side: "BUY",
        order_type: "MARKET",
        strategy_id: "breakout-h1",
        provenance: OWN,
      },
      risk: {
        decided_at: "2026-12-08T06:40:01Z",
        status: "APPROVED",
        volume_lots: "0.01",
        failed_rules: [],
        risk_amount: null,
        margin_required: null,
        ledger_equity_before: null,
        provenance: INTENT,
      },
      compliance: {
        decided_at: "2026-12-08T06:40:02Z",
        status: "ALLOWED",
        not_before: null,
        failed_rules: [],
        provenance: INTENT,
      },
      command: {
        created_at: "2026-12-08T06:40:03Z",
        expires_at: "2026-12-08T06:45:03Z",
        signed: true,
        provenance: INTENT,
      },
      execution: {
        reported_at: "2026-12-08T06:40:04Z",
        status: "REJECTED",
        broker_retcode: null,
        fill_price: null,
        filled_volume_lots: null,
        slippage_points: null,
        broker_ticket_present: false,
        provenance: OWN,
      },
    },
  ],
};

function usage(
  limit: LimitUsageView["limit"],
  used: string | null,
  used_availability: Availability,
): LimitUsageView {
  return { limit, max: "5", unit: "COUNT", used, used_availability };
}

function risk(limits: LimitUsageView[]): RiskResponse {
  return {
    meta: META,
    mandates_availability: "AVAILABLE",
    mandates: [
      {
        mandate_id: "m1-sim",
        version: 1,
        account_refs: [],
        simulated_account_refs: ["sim-test"],
        withheld_account_refs: 0,
        limits,
      },
    ],
    kill_switch: {
      availability: "AVAILABLE",
      level: "NONE",
      since: AT,
      recorded_at: AT,
      service_beat_at: null,
      source: { name: "tia.kill_switch_states", data_origin: null },
    },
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

function serve(path: string, body: unknown) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      if (String(input).replace("/api/v1/", "") !== path) throw new TypeError("Failed to fetch");
      return new Response(JSON.stringify(body), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }),
  );
}

async function limitsPanel(limits: LimitUsageView[]): Promise<HTMLElement> {
  serve("risk", risk(limits));
  renderApp("/risk", operationalDataSource);
  const panel = await screen.findByRole(
    "region",
    { name: "Utilisation des limites du mandat" },
    { timeout: 5000 },
  );
  await within(panel).findByRole("table", {}, { timeout: 5000 });
  return panel;
}

const NOT_READ_NOTE = /Positions et trades ne sont pas lus/;

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("an order refused without any broker answer", () => {
  it("is shown as « refusé », never as refused by the broker", async () => {
    serve("simulation-chain", NEVER_SENT);
    renderApp("/simulation", operationalDataSource);
    await waitFor(() => expect(document.querySelector("[data-step='execution']")).not.toBeNull(), {
      timeout: 5000,
    });
    const execution = document.querySelector<HTMLElement>("[data-step='execution']");
    expect(execution?.textContent).toContain("refusé");
    expect(screen.getByRole("main").textContent).not.toMatch(/refusé par le courtier/i);
  });
});

describe("the note under the limits", () => {
  it("is absent when positions and trades are read", async () => {
    const panel = await limitsPanel([
      usage("risk_per_trade", null, "NOT_DEPLOYED"),
      usage("max_positions", "1", "AVAILABLE"),
      usage("max_trades_per_day", "0", "AVAILABLE"),
    ]);
    expect(panel.textContent).not.toMatch(NOT_READ_NOTE);
  });

  it("is absent when a source exists but did not answer", async () => {
    const panel = await limitsPanel([
      usage("max_positions", null, "UNAVAILABLE"),
      usage("max_trades_per_day", null, "UNKNOWN"),
    ]);
    expect(within(panel).getAllByText("Non lue")).toHaveLength(2);
    expect(panel.textContent).not.toMatch(NOT_READ_NOTE);
  });

  it("is absent when only one of the two is read", async () => {
    const panel = await limitsPanel([
      usage("max_positions", "1", "AVAILABLE"),
      usage("max_trades_per_day", null, "UNKNOWN"),
    ]);
    expect(panel.textContent).not.toMatch(NOT_READ_NOTE);
  });

  // Essai de garde : vert avant et après.
  it("stays while no source gives positions or trades", async () => {
    const panel = await limitsPanel([
      usage("risk_per_trade", null, "NOT_DEPLOYED"),
      usage("max_positions", null, "NOT_DEPLOYED"),
      usage("max_trades_per_day", null, "NOT_DEPLOYED"),
    ]);
    expect(panel.textContent).toMatch(NOT_READ_NOTE);
  });
});
