/**
 * Écran « Simulation » du MVP (/simulation), phase 1 : tests rouges, écrits avant l'écran.
 * 1. Lecture seule : aucun champ, formulaire, liste de choix, bouton ni lien dans le contenu de l'écran.
 * 2. Une chaîne par intention, dans l'ordre de la réponse ; une chaîne refusée cite sa règle et s'arrête là.
 * 3. Chaque bloc affiche sa provenance : « simulé », « historique externe », « mesure XM démo » ou « provenance
 *    inconnue » ; une provenance héritée le dit (« héritée de l'intention »). « Transaction exécutée sur XM (démo) »
 *    seulement pour une exécution XM_DEMO remplie dont le courtier a rendu un ticket (booléen, jamais sa valeur).
 * 4. Un montant non lu s'affiche « non lu », jamais 0.
 * 5. NOT_DEPLOYED : l'écran dit que la lecture n'est pas déployée, sans chaîne ; échec : « API locale injoignable ».
 * 6. En maquette : aucune requête, des chaînes d'exemple marquées « maquette ».
 */
import { screen, waitFor, within } from "@testing-library/react";
import type {
  ResponseMeta,
  SimulatedPositionView,
  SimulationChainResponse,
  SimulationChainView,
} from "@/api/generated";
import { operationalDataSource } from "@/data/operationalSource";
import { axeViolations } from "@/test/axe";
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
      status: "FILLED",
      broker_retcode: 10009,
      fill_price: "1.08412",
      filled_volume_lots: "0.01",
      slippage_points: 2,
      broker_ticket_present: true,
      provenance: OWN,
    },
    ...over,
  };
}

const FILLED = "01890a5d-ac96-774b-bcce-b302099a8057";
const REFUSED = "01890a5d-ac96-774b-bcce-b302099a8059";
const DEMO = "01890a5d-ac96-774b-bcce-b302099a8064";
const DEMO_NO_TICKET = "01890a5d-ac96-774b-bcce-b302099a8065";

const refused = chain(REFUSED, {
  risk: {
    decided_at: "2026-12-08T06:50:01Z",
    status: "REJECTED",
    volume_lots: null,
    failed_rules: [{ rule_id: "max-open-risk" }],
    risk_amount: null,
    margin_required: null,
    ledger_equity_before: null,
    provenance: INTENT,
  },
  compliance: null,
  command: null,
  execution: null,
});

function demo(id: string, ticket: boolean): SimulationChainView {
  const base = chain(id);
  if (!base.execution) throw new Error("execution expected");
  return {
    ...base,
    intent: { ...base.intent, provenance: { origin: "XM_DEMO", basis: "OWN" } },
    execution: {
      ...base.execution,
      broker_ticket_present: ticket,
      provenance: { origin: "XM_DEMO", basis: "OWN" },
    },
  };
}

const POSITION: SimulatedPositionView = {
  trade_id: "01890a5d-ac96-774b-bcce-b302099a8058",
  symbol: "EURUSD",
  side: "BUY",
  status: "OPEN",
  opened_at: "2026-12-08T06:40:04Z",
  closed_at: null,
  volume_lots: "0.01",
  entry_price: "1.08412",
  exit_price: null,
  r_multiple: null,
  net_profit: null,
  provenance: OWN,
};

function response(over: Partial<SimulationChainResponse> = {}): SimulationChainResponse {
  return {
    meta: META,
    availability: "AVAILABLE",
    chains: [chain(FILLED), refused],
    positions: [POSITION],
    lost_sessions: [],
    ...over,
  };
}

const fetchMock = vi.fn();

function serve(body: SimulationChainResponse | undefined) {
  fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
    const path = String(input).replace("/api/v1/", "");
    if (path !== "simulation-chain" || body === undefined) throw new TypeError("Failed to fetch");
    return new Response(JSON.stringify(body), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  });
  vi.stubGlobal("fetch", fetchMock);
}

async function page(source = operationalDataSource): Promise<HTMLElement> {
  renderApp("/simulation", source);
  await screen.findByRole("heading", { level: 1, name: "Simulation" }, { timeout: 5000 });
  await waitFor(() => expect(document.querySelectorAll("[data-skeleton]")).toHaveLength(0), {
    timeout: 5000,
  });
  return screen.getByRole("main");
}

async function chains(): Promise<HTMLElement[]> {
  const main = await page();
  await waitFor(() => expect(main.querySelectorAll("article[data-chain]").length).toBeGreaterThan(0), {
    timeout: 5000,
  });
  return [...main.querySelectorAll<HTMLElement>("article[data-chain]")];
}

function step(c: HTMLElement, name: string): HTMLElement {
  const found = c.querySelector<HTMLElement>(`[data-step='${name}']`);
  if (!found) throw new Error(`step ${name} not shown`);
  return found;
}

function provenanceOf(el: HTMLElement): string {
  return el.querySelector("[data-provenance]")?.textContent ?? "";
}

afterEach(() => {
  fetchMock.mockReset();
  vi.unstubAllGlobals();
});

describe("/simulation: read-only execution chain", () => {
  it("has no input, form, select, text area, button or link in its content", async () => {
    serve(response());
    await chains();
    const main = screen.getByRole("main");
    expect(main.querySelectorAll("input, form, select, textarea, button, [role='button']")).toHaveLength(0);
    expect(main.querySelectorAll("[contenteditable], a[href]")).toHaveLength(0);
  });

  it("shows one chain per intent in the order of the response", async () => {
    serve(response());
    const all = await chains();
    expect(all.map((c) => c.dataset.chain)).toEqual([FILLED, REFUSED]);
  });

  it("cites the failed rule of a refused chain and stops there", async () => {
    serve(response());
    const c = (await chains())[1];
    if (!c) throw new Error("refused chain not shown");
    expect(step(c, "risk").textContent).toContain("max-open-risk");
    expect(step(c, "risk").textContent).toContain("refusé");
    for (const name of ["compliance", "command", "execution"]) {
      expect(step(c, name).textContent).toContain("non atteint");
    }
  });

  it("shows the provenance of every block, and says when it is inherited from the intent", async () => {
    serve(response());
    const c = (await chains())[0];
    if (!c) throw new Error("chain not shown");
    expect(provenanceOf(step(c, "intent"))).toBe("simulé");
    for (const name of ["risk", "compliance", "command"]) {
      expect(provenanceOf(step(c, name))).toBe("simulé (héritée de l'intention)");
    }
    expect(provenanceOf(step(c, "execution"))).toBe("simulé");
    const position = screen.getByRole("main").querySelector<HTMLElement>("[data-position]");
    if (!position) throw new Error("position not shown");
    expect(provenanceOf(position)).toBe("simulé");
  });

  it("says executed on XM only for a filled XM demo execution with a broker ticket", async () => {
    serve(response({ chains: [demo(DEMO, true), demo(DEMO_NO_TICKET, false)] }));
    const [withTicket, withoutTicket] = await chains();
    if (!withTicket || !withoutTicket) throw new Error("chains not shown");
    expect(provenanceOf(step(withTicket, "execution"))).toBe("transaction exécutée sur XM (démo)");
    expect(provenanceOf(step(withoutTicket, "execution"))).toBe("mesure XM démo");
    expect(provenanceOf(step(withTicket, "intent"))).toBe("mesure XM démo");
  });

  it("names an unknown provenance and never invents one", async () => {
    const unknown = chain(FILLED);
    serve(
      response({
        chains: [
          {
            ...unknown,
            command: unknown.command && {
              ...unknown.command,
              provenance: { origin: "UNKNOWN", basis: "UNKNOWN" },
            },
          },
        ],
      }),
    );
    const c = (await chains())[0];
    if (!c) throw new Error("chain not shown");
    expect(provenanceOf(step(c, "command"))).toBe("provenance inconnue");
  });

  it("shows an unread amount as unread, never as zero", async () => {
    serve(response());
    const c = (await chains())[0];
    if (!c) throw new Error("chain not shown");
    const risk = step(c, "risk");
    expect(within(risk).getAllByText("non lu").length).toBeGreaterThanOrEqual(3);
    expect(risk.textContent).not.toMatch(/(^|\s)0([.,]0+)?(\s|$)/);
  });

  it("shows no signature, key, ticket value or account identity", async () => {
    serve(response());
    await chains();
    const text = screen.getByRole("main").textContent ?? "";
    expect(text).toContain("signée");
    expect(text).not.toMatch(/signature|key_id|ticket n|login|serveur/i);
  });

  it("says the reading is not deployed, with no chain", async () => {
    serve(response({ availability: "NOT_DEPLOYED", chains: [], positions: [] }));
    const main = await page();
    await within(main).findByText(/Lecture non déployée/, {}, { timeout: 5000 });
    expect(main.querySelectorAll("article[data-chain]")).toHaveLength(0);
  });

  it("says the local API is unreachable, with no chain", async () => {
    serve(undefined);
    const main = await page();
    const panel = within(main).getByRole("heading", { name: "Chaînes d'exécution" }).closest("section");
    if (!panel) throw new Error("chains panel not shown");
    await within(panel).findByText("API locale injoignable.", {}, { timeout: 5000 });
    expect(main.querySelectorAll("article[data-chain]")).toHaveLength(0);
  });

  it("makes no request in the mock-up and marks its example chains", async () => {
    vi.stubGlobal("fetch", fetchMock);
    renderApp("/simulation");
    await screen.findByRole("heading", { level: 1, name: "Simulation" }, { timeout: 5000 });
    const main = screen.getByRole("main");
    await waitFor(() => expect(main.querySelectorAll("article[data-chain]").length).toBeGreaterThan(0));
    expect(within(main).getAllByText(/maquette/i).length).toBeGreaterThan(0);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("has no axe violation", async () => {
    serve(response());
    await chains();
    expect(await axeViolations(document.body)).toEqual([]);
  });
});
