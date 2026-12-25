/**
 * Heure de fermeture d'une position simulée : écrite à la seconde si la position est fermée, « — » si elle est ouverte,
 * « aucune fermeture écrite » si elle est perdue ou non confirmée, « non lu » si l'heure ou l'état manque.
 */
import { screen, waitFor } from "@testing-library/react";
import type { ResponseMeta, SimulatedPositionView, SimulationChainResponse } from "@/api/generated";
import { operationalDataSource } from "@/data/operationalSource";
import { renderApp } from "@/test/render";

const CLOSED_AT = "2026-12-08T08:04:09Z";

const META: ResponseMeta = {
  api_version: "v1",
  generated_at: "2026-12-08T10:00:00Z",
  database: "AVAILABLE",
  environment: "SIMULATION",
  read_only: true,
};

function position(
  status: SimulatedPositionView["status"],
  closed_at: SimulatedPositionView["closed_at"] = null,
): SimulatedPositionView {
  return {
    trade_id: "01890a5d-ac96-774b-bcce-b302099a8058",
    symbol: "EURUSD",
    side: "BUY",
    status,
    opened_at: "2026-12-08T08:00:00Z",
    closed_at,
    volume_lots: "0.01",
    entry_price: "1.08412",
    exit_price: null,
    r_multiple: null,
    net_profit: null,
    provenance: { origin: "SIMULATED", basis: "OWN" },
  };
}

const fetchMock = vi.fn();

async function closedCell(shown: SimulatedPositionView): Promise<HTMLElement> {
  const body: SimulationChainResponse = {
    meta: META,
    availability: "AVAILABLE",
    chains: [],
    positions: [shown],
    lost_sessions: [],
  };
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
  await waitFor(() => expect(document.querySelector("[data-position]")).not.toBeNull(), { timeout: 5000 });
  const cell = document.querySelector<HTMLElement>('[data-position] [data-field="closed"]');
  if (!cell) throw new Error("closing time cell not shown");
  return cell;
}

afterEach(() => {
  fetchMock.mockReset();
  vi.unstubAllGlobals();
});

describe("/simulation: closing time of a position", () => {
  it("shows the closing time to the second, under its own column", async () => {
    const cell = await closedCell(position("CLOSED", CLOSED_AT));
    expect(screen.queryByRole("columnheader", { name: "Fermée" })).not.toBeNull();
    expect(cell.querySelector("time")?.getAttribute("datetime")).toBe(CLOSED_AT);
    expect(cell.textContent).toContain("08:04:09");
  });

  it("shows a dash for an open position only", async () => {
    const cell = await closedCell(position("OPEN"));
    expect(cell.textContent).toBe("—");
  });

  it("says the closing time of a closed position is unread when it is missing", async () => {
    const cell = await closedCell(position("CLOSED"));
    expect(cell.textContent).toBe("non lu");
  });

  it("says nothing about a closing when the state is unread", async () => {
    const cell = await closedCell(position(null));
    expect(cell.textContent).toBe("non lu");
  });

  it.each(["LOST", "UNCONFIRMED"] as const)(
    "says no closing is written for a %s position",
    async (status) => {
      const cell = await closedCell(position(status));
      expect(cell.textContent).toBe("aucune fermeture écrite");
    },
  );
});
