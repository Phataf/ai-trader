/**
 * Ce que les écrans disent de la simulation lue dans les vues (migration 0019) : ce qui n'est pas lu ne se lit jamais
 * comme « non », « zéro » ni « aucun ».
 */
import { screen, waitFor, within } from "@testing-library/react";
import type {
  IncidentsResponse,
  ResponseMeta,
  SimulationChainResponse,
  SimulationChainView,
} from "@/api/generated";
import { operationalDataSource } from "@/data/operationalSource";
import { renderApp } from "@/test/render";

const META: ResponseMeta = {
  api_version: "v1",
  generated_at: "2026-12-08T07:00:00Z",
  database: "AVAILABLE",
  environment: "SIMULATION",
  read_only: true,
};
const OWN = { origin: "SIMULATED", basis: "OWN" } as const;
const INTENT = { origin: "SIMULATED", basis: "INTENT" } as const;

function chain(id: string, over: Partial<SimulationChainView> = {}): SimulationChainView {
  return {
    intent: {
      intent_id: id,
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
      risk_amount: "2.5",
      margin_required: "10",
      ledger_equity_before: "100",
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
      signed: null,
      provenance: INTENT,
    },
    execution: {
      reported_at: "2026-12-08T06:40:04Z",
      status: "FILLED",
      broker_retcode: null,
      fill_price: null,
      filled_volume_lots: null,
      slippage_points: null,
      broker_ticket_present: "UNREAD",
      provenance: OWN,
    },
    ...over,
  };
}

const READ = "01890a5d-ac96-774b-bcce-b302099a8057";
const NO_COMMAND = "01890a5d-ac96-774b-bcce-b302099a8059";
const NO_DECISION = "01890a5d-ac96-774b-bcce-b302099a8064";

function chainsResponse(chains: SimulationChainView[]): SimulationChainResponse {
  return { meta: META, availability: "AVAILABLE", chains, positions: [], lost_sessions: [] };
}

function incidents(over: Partial<IncidentsResponse> = {}): IncidentsResponse {
  return {
    meta: META,
    blocks_availability: "NOT_DEPLOYED",
    blocks: [],
    refusals_availability: "AVAILABLE",
    refusals: [],
    unrecorded_refusals: 0,
    lost_intents: 0,
    audit_availability: "NOT_DEPLOYED",
    audit: [],
    ...over,
  };
}

const fetchMock = vi.fn();

function serve(route: string, body: unknown) {
  fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
    if (String(input).replace("/api/v1/", "") !== route) throw new TypeError("Failed to fetch");
    return new Response(JSON.stringify(body), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  });
  vi.stubGlobal("fetch", fetchMock);
}

async function cards(all: SimulationChainView[]): Promise<HTMLElement[]> {
  serve("simulation-chain", chainsResponse(all));
  renderApp("/simulation", operationalDataSource);
  await waitFor(() => expect(document.querySelectorAll("article[data-chain]")).toHaveLength(all.length), {
    timeout: 5000,
  });
  return [...document.querySelectorAll<HTMLElement>("article[data-chain]")];
}

function step(card: HTMLElement | undefined, name: string): HTMLElement {
  const found = card?.querySelector<HTMLElement>(`[data-step='${name}']`);
  if (!found) throw new Error(`step ${name} not shown`);
  return found;
}

async function section(id: string, body: IncidentsResponse): Promise<HTMLElement> {
  serve("incidents", body);
  renderApp("/incidents", operationalDataSource);
  await screen.findByRole("heading", { name: "Refus" }, { timeout: 5000 });
  const found = document.querySelector<HTMLElement>(`section[aria-labelledby='${id}-title']`);
  if (!found) throw new Error(`section ${id} not shown`);
  return found;
}

afterEach(() => {
  fetchMock.mockReset();
  vi.unstubAllGlobals();
});

describe("/simulation: what is not read is never a « no »", () => {
  it("never says executed on XM for a ticket presence that was not read", async () => {
    const base = chain(READ);
    if (!base.execution) throw new Error("execution expected");
    const unread: SimulationChainView = {
      ...base,
      execution: { ...base.execution, provenance: { origin: "XM_DEMO", basis: "OWN" } },
    };
    const [card] = await cards([unread]);
    const execution = step(card, "execution");
    expect(execution.querySelector("[data-provenance]")?.textContent).toBe("mesure XM démo");
    expect(execution.textContent).toContain("Ticket du courtiernon lu");
  });

  it("marks every simulated amount and leaves an unread signature unread", async () => {
    const [card] = await cards([chain(READ)]);
    expect(within(step(card, "risk")).getAllByText("SIMULÉ")).toHaveLength(3);
    expect(step(card, "command").textContent).toContain("non lu");
    expect(step(card, "command").textContent).not.toContain("non signée");
  });

  it("shows an unsettled or unknown outcome as written, never as not sent", async () => {
    const base = chain(READ);
    if (!base.execution) throw new Error("execution expected");
    const execution = base.execution;
    const [unknown, sending] = await cards([
      chain(READ, { execution: { ...execution, status: null, reported_at: null } }),
      chain(NO_COMMAND, { execution: { ...execution, status: "SENDING" } }),
    ]);
    expect(step(unknown, "execution").textContent).toContain("inconnu");
    expect(step(unknown, "execution").textContent).not.toContain("non atteint");
    expect(step(sending, "execution").textContent).toContain("en envoi");
  });

  it("says unread rules are unread, never that there is none", async () => {
    const base = chain(READ);
    if (!base.risk) throw new Error("risk expected");
    const [card] = await cards([chain(READ, { risk: { ...base.risk, failed_rules: null } })]);
    expect(step(card, "risk").textContent).toContain("non lues");
    expect(step(card, "risk").textContent).not.toContain("aucune");
  });

  it("keeps a damaged position on the screen, state and result unknown", async () => {
    serve("simulation-chain", {
      ...chainsResponse([]),
      positions: [
        {
          trade_id: READ,
          symbol: null,
          side: null,
          status: null,
          opened_at: null,
          closed_at: null,
          volume_lots: null,
          entry_price: null,
          exit_price: null,
          r_multiple: null,
          net_profit: null,
          provenance: OWN,
        },
      ],
    });
    renderApp("/simulation", operationalDataSource);
    await waitFor(() => expect(document.querySelector("[data-position]")).not.toBeNull(), { timeout: 5000 });
    const row = document.querySelector("[data-position]")?.textContent ?? "";
    expect(row).toContain("inconnu");
    expect(row).not.toMatch(/ouverte|fermée/);
  });

  it("says approved with no command, and no decision recorded, instead of « not reached »", async () => {
    const [noCommand, noDecision] = await cards([
      chain(NO_COMMAND, { command: null, execution: null }),
      chain(NO_DECISION, { risk: null, compliance: null, command: null, execution: null }),
    ]);
    expect(step(noCommand, "command").textContent).toContain("approuvée, aucune commande émise");
    expect(step(noDecision, "risk").textContent).toContain("aucune décision enregistrée");
  });
});

describe("/incidents: an unread list is never « none »", () => {
  it("says the simulated service publishes no durable block", async () => {
    const blocks = await section("incidents-blocks", incidents());
    expect(blocks.textContent).toContain("non lu pour le service simulé");
    expect(blocks.textContent).not.toMatch(/aucun blocage|Aucune ligne/i);
  });

  it("counts the refusals of the audit instead of showing an empty list", async () => {
    const refusals = await section("incidents-refusals", incidents({ unrecorded_refusals: 2 }));
    expect(refusals.textContent).toContain("2 ordres refusés");
    expect(refusals.textContent).not.toContain("Aucune ligne");
  });

  it("says the number is unknown when the audit is not read", async () => {
    const refusals = await section("incidents-refusals", incidents({ unrecorded_refusals: null }));
    expect(refusals.textContent).toContain("inconnu");
    expect(refusals.textContent).not.toContain("Aucune ligne");
  });

  it("keeps two refusals of one intent by one engine apart", async () => {
    const errors = vi.spyOn(console, "error");
    const first = {
      decided_at: "2026-12-08T06:41:00Z",
      engine: "RISK",
      intent_id: READ,
      failed_rules: null,
      provenance: INTENT,
    } as const;
    const refusals = await section(
      "incidents-refusals",
      incidents({ refusals: [first, { ...first, decided_at: "2026-12-08T06:42:00Z" }] }),
    );
    expect(refusals.querySelectorAll("[data-refusal]")).toHaveLength(2);
    expect(errors.mock.calls.map(String).join("\n")).not.toContain("same key");
    errors.mockRestore();
  });
});
