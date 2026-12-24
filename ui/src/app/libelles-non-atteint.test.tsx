/**
 * « Non atteint » affirme qu'un refus en amont a arrêté la chaîne. Sans ce refus (décision absente, report, commande
 * absente), le résumé et la carte de /simulation disent « non établi ».
 */
import { waitFor } from "@testing-library/react";
import type { SimulationChainResponse, SimulationChainView } from "@/api/generated";
import { operationalDataSource } from "@/data/operationalSource";
import { renderApp } from "@/test/render";

const OWN = { origin: "SIMULATED", basis: "OWN" } as const;
const INTENT = { origin: "SIMULATED", basis: "INTENT" } as const;

type Risk = NonNullable<SimulationChainView["risk"]>;
type Compliance = NonNullable<SimulationChainView["compliance"]>;

function risk(status: Risk["status"] = "APPROVED"): Risk {
  return {
    decided_at: "2026-12-08T06:40:01Z",
    status,
    volume_lots: "0.01",
    failed_rules: [],
    risk_amount: null,
    margin_required: null,
    ledger_equity_before: null,
    provenance: INTENT,
  };
}

function compliance(status: Compliance["status"] = "ALLOWED"): Compliance {
  return {
    decided_at: "2026-12-08T06:40:02Z",
    status,
    not_before: null,
    failed_rules: [],
    provenance: INTENT,
  };
}

function chain(over: Partial<SimulationChainView>): SimulationChainView {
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
    risk: risk(),
    compliance: compliance(),
    command: null,
    execution: null,
    ...over,
  };
}

async function card(shown: SimulationChainView) {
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
  const article = document.querySelector("article[data-chain]");
  const list = article?.querySelector("ol");
  return {
    summary: list?.getAttribute("aria-label") ?? "",
    step: (name: string) => article?.querySelector(`[data-step='${name}']`)?.textContent ?? "",
  };
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("a step stopped by no refusal is « non établi », never « non atteint »", () => {
  it("without a recorded risk decision", async () => {
    const { summary, step } = await card(chain({ risk: null, compliance: null }));
    expect(summary).toContain("Compliance : non établi");
    expect(summary).toContain("Commande signée : non établi");
    expect(summary).toContain("Exécution : non établi");
    expect(summary).not.toContain("non atteint");
    for (const name of ["compliance", "command", "execution"]) {
      expect(step(name)).toContain("non établi");
      expect(step(name)).not.toContain("non atteint");
    }
  });

  it("with an approved risk and no compliance decision", async () => {
    const { summary, step } = await card(chain({ compliance: null }));
    expect(summary).toContain("Compliance : non établi");
    expect(summary).toContain("Commande signée : non établi");
    expect(summary).not.toContain("non atteint");
    expect(step("compliance")).toContain("non établi");
    expect(step("command")).not.toContain("non atteint");
    expect(step("execution")).toContain("non établi");
  });

  it("with both decisions in favour and no command", async () => {
    const { summary, step } = await card(chain({}));
    expect(summary).toContain("Commande signée : non établi");
    expect(summary).toContain("Exécution : non établi");
    expect(step("execution")).toContain("non établi");
  });

  it("with a delayed compliance decision", async () => {
    const { summary, step } = await card(chain({ compliance: compliance("DELAYED") }));
    expect(summary).toContain("Compliance : en attente");
    expect(summary).toContain("Commande signée : non établi");
    expect(summary).not.toContain("non atteint");
    expect(step("command")).toContain("non établi");
  });
});

// Essais de garde : verts avant et après.
describe("guard: a refusal upstream still says « non atteint »", () => {
  it("after a refusal by the Compliance Engine", async () => {
    const { summary, step } = await card(chain({ compliance: compliance("REJECTED") }));
    expect(summary).toContain("Commande signée : non atteint");
    expect(summary).toContain("Exécution : non atteint");
    expect(step("command")).toContain("non atteint");
    expect(step("execution")).toContain("non atteint");
  });

  it("after a refusal by the Risk Engine", async () => {
    const { summary, step } = await card(chain({ risk: risk("REJECTED"), compliance: null }));
    expect(summary).toContain("Compliance : non atteint");
    expect(step("compliance")).toContain("non atteint");
    expect(step("execution")).toContain("non atteint");
  });

  it("keeps the sentence for an approved intent with no command", async () => {
    const { step } = await card(chain({}));
    expect(step("command")).toContain("approuvée, aucune commande émise");
  });
});
