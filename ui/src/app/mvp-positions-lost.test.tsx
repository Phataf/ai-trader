/**
 * Positions perdues avec la session simulée : l'écran les dit perdues, avec leur nombre minimal et la date du dernier
 * relevé ; jamais fermées, jamais « aucune position » quand une perte reste possible. Les cas « guard: » protègent un
 * comportement qui existe déjà.
 */
import { screen, waitFor } from "@testing-library/react";
import type {
  LostSessionView,
  ResponseMeta,
  SimulatedPositionView,
  SimulationChainResponse,
} from "@/api/generated";
import { operationalDataSource } from "@/data/operationalSource";
import { renderApp } from "@/test/render";

const NO_POSITION = "Aucune position lue.";

const META: ResponseMeta = {
  api_version: "v1",
  generated_at: "2026-12-08T10:00:00Z",
  database: "AVAILABLE",
  environment: "SIMULATION",
  read_only: true,
};

function position(status: SimulatedPositionView["status"]): SimulatedPositionView {
  return {
    trade_id: "01890a5d-ac96-774b-bcce-b302099a8058",
    symbol: "EURUSD",
    side: "BUY",
    status,
    opened_at: "2026-12-08T08:00:00Z",
    closed_at: null,
    volume_lots: "0.01",
    entry_price: "1.08412",
    exit_price: null,
    r_multiple: null,
    net_profit: null,
    provenance: { origin: "SIMULATED", basis: "OWN" },
  };
}

function lost(over: Partial<LostSessionView> = {}): LostSessionView {
  return {
    session_ref: "sim-s01",
    standing: "LOST",
    positions_at_least: null,
    last_reading_at: null,
    unsettled_openings: 0,
    unrecorded_fills: 0,
    reading_mismatch: false,
    ...over,
  };
}

function response(over: Partial<SimulationChainResponse> = {}): SimulationChainResponse {
  return {
    meta: META,
    availability: "AVAILABLE",
    chains: [],
    positions: [],
    lost_sessions: [],
    ...over,
  };
}

const fetchMock = vi.fn();

async function panelText(body: SimulationChainResponse): Promise<string> {
  fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
    if (String(input).replace("/api/v1/", "") !== "simulation-chain") throw new TypeError("Failed to fetch");
    return new Response(JSON.stringify(body), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  });
  vi.stubGlobal("fetch", fetchMock);
  renderApp("/simulation", operationalDataSource);
  await screen.findByRole("heading", { level: 1, name: "Simulation" }, { timeout: 5000 });
  await waitFor(() => expect(document.querySelectorAll("[data-skeleton]")).toHaveLength(0), {
    timeout: 5000,
  });
  const found = document.querySelector<HTMLElement>("#simulation-chain");
  if (!found) throw new Error("simulation panel not shown");
  return found.textContent ?? "";
}

afterEach(() => {
  fetchMock.mockReset();
  vi.unstubAllGlobals();
});

describe("/simulation: positions lost with their session", () => {
  it("shows a lost position as lost, neither open nor closed", async () => {
    await panelText(response({ positions: [position("LOST")] }));
    const row = document.querySelector("[data-position]")?.textContent ?? "";
    expect(row).toContain("perdue avec la session");
    expect(row).not.toMatch(/ouverte|fermée/);
  });

  it("says an unconfirmed position is not confirmed", async () => {
    await panelText(response({ positions: [position("UNCONFIRMED")] }));
    const row = document.querySelector("[data-position]")?.textContent ?? "";
    expect(row).toContain("état non confirmé");
    expect(row).not.toMatch(/ouverte|fermée/);
  });

  it("gives the minimum number lost and the date of the last reading", async () => {
    const body = response({
      positions: [position("LOST")],
      lost_sessions: [lost({ positions_at_least: 2, last_reading_at: "2026-12-08T09:00:00Z" })],
    });
    const text = await panelText(body);
    expect(text).toContain("sim-s01 : au moins 2 positions perdues avec la session.");
    expect(text).toContain("Dernier relevé du compte");
  });

  it("does not say there was no position when an opening stayed without outcome", async () => {
    const text = await panelText(response({ lost_sessions: [lost({ unsettled_openings: 1 })] }));
    expect(text).toContain("sim-s01 : session finie, nombre de positions perdues inconnu.");
    expect(text).toContain("1 commande d'ouverture sans issue.");
    expect(text).toContain("Dernier relevé du compte : non lu");
    expect(text).not.toContain(NO_POSITION);
  });

  it("says a filled opening has no written deal, and that the reading disagrees", async () => {
    const text = await panelText(
      response({
        lost_sessions: [lost({ positions_at_least: 1, unrecorded_fills: 1, reading_mismatch: true })],
      }),
    );
    expect(text).toContain("au moins 1 position perdue avec la session.");
    expect(text).toContain("1 exécution sans transaction écrite.");
    expect(text).toContain("ne concordent pas");
    expect(text).not.toContain(NO_POSITION);
  });

  it("says the state is unconfirmed for a session without a written end", async () => {
    const text = await panelText(
      response({ lost_sessions: [lost({ standing: "UNCONFIRMED", positions_at_least: 1 })] }),
    );
    expect(text).toContain("sim-s01 : état non confirmé, au moins 1 position.");
    expect(text).not.toContain("perdue");
  });

  it("does not say there was no position when the session journal is not read", async () => {
    const text = await panelText(response({ lost_sessions: null }));
    expect(text).toContain("aucune position n'est confirmée ouverte");
    expect(text).not.toContain(NO_POSITION);
  });

  it("says the database is unreachable when it is cut", async () => {
    const text = await panelText(
      response({
        meta: { ...META, database: "UNAVAILABLE", environment: null },
        availability: "UNAVAILABLE",
        lost_sessions: null,
      }),
    );
    expect(text).toContain("Base de données injoignable : rien n'est lu.");
    expect(text).not.toContain(NO_POSITION);
  });

  it("guard: says no position was read when none is and no loss is possible", async () => {
    const text = await panelText(response());
    expect(text).toContain(NO_POSITION);
  });
});
