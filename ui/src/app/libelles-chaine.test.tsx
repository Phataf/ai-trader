/**
 * Résumé de la chaîne sur /simulation (pastilles et texte lu par un lecteur d'écran) : il ne dit « refusé », « non
 * exécuté » ou « non atteint » que si la réponse le prouve.
 */
import { waitFor } from "@testing-library/react";
import type { ExecutionStepView, SimulationChainResponse, SimulationChainView } from "@/api/generated";
import { operationalDataSource } from "@/data/operationalSource";
import { renderApp } from "@/test/render";

const OWN = { origin: "SIMULATED", basis: "OWN" } as const;
const INTENT = { origin: "SIMULATED", basis: "INTENT" } as const;

function chain(over: Partial<SimulationChainView> = {}): SimulationChainView {
  return {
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
    execution: null,
    ...over,
  };
}

function outcome(status: ExecutionStepView["status"], filled: string | null = null): ExecutionStepView {
  return {
    reported_at: "2026-12-08T06:40:04Z",
    status,
    broker_retcode: null,
    fill_price: null,
    filled_volume_lots: filled,
    slippage_points: null,
    broker_ticket_present: "UNREAD",
    provenance: OWN,
  };
}

async function summary(shown: SimulationChainView) {
  const body: SimulationChainResponse = {
    meta: {
      api_version: "v1",
      generated_at: "2026-12-08T07:00:00Z",
      database: "AVAILABLE",
      environment: "SIMULATION",
      read_only: true,
    },
    availability: "AVAILABLE",
    chains: [shown],
    positions: [],
    lost_sessions: [],
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      if (String(input).replace("/api/v1/", "") !== "simulation-chain")
        throw new TypeError("Failed to fetch");
      return new Response(JSON.stringify(body), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }),
  );
  renderApp("/simulation", operationalDataSource);
  await waitFor(() => expect(document.querySelector("article[data-chain] ol")).not.toBeNull(), {
    timeout: 5000,
  });
  const list = document.querySelector("article[data-chain] ol");
  const stations = [...(list?.querySelectorAll("li") ?? [])];
  return {
    text: list?.getAttribute("aria-label") ?? "",
    states: stations.map((li) => li.getAttribute("data-state")),
  };
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("the chain summary of an order that did not execute", () => {
  it.each(["CANCELLED", "EXPIRED", "FAILED"] as const)("says « non exécuté » for %s", async (status) => {
    const { text, states } = await summary(chain({ execution: outcome(status) }));
    expect(text).toContain("Exécution : non exécuté");
    expect(states[4]).toBe("not_executed");
  });

  it("never says « non exécuté » when part of the volume was filled before the cancellation", async () => {
    const { text, states } = await summary(chain({ execution: outcome("CANCELLED", "0.01") }));
    expect(text).toContain("Exécution : non établi");
    expect(states[4]).toBe("unknown");
  });
});

describe("the chain summary of what is not established", () => {
  it("says « issue incertaine » for an unknown outcome", async () => {
    const { text, states } = await summary(chain({ execution: outcome("UNKNOWN") }));
    expect(text).toContain("Exécution : issue incertaine");
    expect(states[4]).toBe("uncertain");
  });

  it.each([
    ["a command with no written outcome", null],
    ["an outcome that cannot be read", outcome(null)],
  ])("says « non établi » for %s", async (_case, execution) => {
    const { text, states } = await summary(chain({ execution }));
    expect(text).toContain("Exécution : non établi");
    expect(states[4]).toBe("unknown");
  });

  it("says « non établi » for an intent without a recorded risk decision", async () => {
    const { text, states } = await summary(chain({ risk: null, compliance: null, command: null }));
    expect(text).toContain("Risk Engine : non établi");
    expect(states[1]).toBe("unknown");
  });
});

// Essais de garde : verts avant et après.
describe("guard: what is proven keeps its wording", () => {
  it("says « non atteint » after a refusal by the Risk Engine", async () => {
    const approved = chain().risk;
    if (!approved) throw new Error("risk decision expected");
    const { text } = await summary(
      chain({ risk: { ...approved, status: "REJECTED" }, compliance: null, command: null }),
    );
    expect(text).toContain("Risk Engine : refusé");
    expect(text).toContain("Exécution : non atteint");
  });

  it.each([
    ["REJECTED", "Exécution : refusé"],
    ["PARTIALLY_FILLED", "Exécution : validé"],
    ["SENT", "Exécution : en attente"],
  ] as const)("keeps the wording of %s", async (status, said) => {
    const { text } = await summary(chain({ execution: outcome(status) }));
    expect(text).toContain(said);
  });
});
