/**
 * Sessions du service de contrôle simulé, sur /simulation.
 * 1. Une ligne par session, marquée « SIMULÉ » : début, arrêt demandé, fin et sa nature, limites atteintes.
 * 2. Sans événement de fin : « sans fin écrite », jamais « finie » ; des limites non lues sont « inconnues ».
 * 3. Journal illisible : la raison, aucune session. Non déployé ou injoignable : aucune valeur antérieure.
 * 4. Lecture seule ; aucune requête en maquette.
 */
import { screen, waitFor } from "@testing-library/react";
import type {
  ResponseMeta,
  ServiceSessionsResponse,
  ServiceSessionView,
  SessionJournalProblem,
} from "@/api/generated";
import { operationalDataSource } from "@/data/operationalSource";
import { axeViolations } from "@/test/axe";
import { renderApp } from "@/test/render";

const META: ResponseMeta = {
  api_version: "v1",
  generated_at: "2026-12-24T14:00:00Z",
  database: "AVAILABLE",
  environment: "SIMULATION",
  read_only: true,
};

function session(account_ref: string, over: Partial<ServiceSessionView> = {}): ServiceSessionView {
  return {
    account_ref,
    data_origin: "SIMULATED",
    started_at: "2026-12-24T13:00:00Z",
    stop_requested_at: null,
    ended_at: null,
    end_kind: null,
    limits: null,
    limits_touched: null,
    ...over,
  };
}

const ON_LIMIT = session("sim-s01", {
  stop_requested_at: "2026-12-24T13:40:00Z",
  ended_at: "2026-12-24T13:41:00Z",
  end_kind: "ON_LIMIT",
  limits: ["risk.ledger.loss_budget", "risk.ledger.open_risk"],
  limits_touched: ["risk.ledger.loss_budget", "risk.ledger.open_risk", "risk.ledger.loss_pause"],
});
const ORDINARY = session("sim-s02", {
  ended_at: "2026-12-24T13:50:00Z",
  end_kind: "ORDINARY",
  limits: [],
  limits_touched: [],
});
const UNREAD = session("sim-s03", { ended_at: "2026-12-24T13:55:00Z", end_kind: "NOT_CONSTATED" });
const OPEN = session("sim-s04");

function response(over: Partial<ServiceSessionsResponse> = {}): ServiceSessionsResponse {
  return {
    meta: META,
    availability: "AVAILABLE",
    source: { name: "tia.audit_events", data_origin: "SIMULATED" },
    problem: null,
    sessions: [ON_LIMIT, ORDINARY, UNREAD, OPEN],
    ...over,
  };
}

const fetchMock = vi.fn();

function serve(body: ServiceSessionsResponse | undefined) {
  fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
    const path = String(input).replace("/api/v1/", "");
    if (path !== "service-sessions" || body === undefined) throw new TypeError("Failed to fetch");
    return new Response(JSON.stringify(body), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  });
  vi.stubGlobal("fetch", fetchMock);
}

async function panel(): Promise<HTMLElement> {
  renderApp("/simulation", operationalDataSource);
  await screen.findByRole("heading", { level: 1, name: "Simulation" }, { timeout: 5000 });
  await waitFor(() => expect(document.querySelectorAll("[data-skeleton]")).toHaveLength(0), {
    timeout: 5000,
  });
  const title = screen.getByRole("heading", { name: "Sessions du service simulé" });
  const found = title.closest("section");
  if (!found) throw new Error("sessions panel not shown");
  return found;
}

function rows(el: HTMLElement): HTMLElement[] {
  return [...el.querySelectorAll<HTMLElement>("tr[data-session]")];
}

function cell(row: HTMLElement | undefined, name: string): HTMLElement {
  const found = row?.querySelector<HTMLElement>(`[data-field='${name}']`);
  if (!found) throw new Error(`cell ${name} not shown`);
  return found;
}

function instant(el: HTMLElement): string | null {
  return el.querySelector("time")?.getAttribute("datetime") ?? null;
}

afterEach(() => {
  fetchMock.mockReset();
  vi.unstubAllGlobals();
});

describe("/simulation: sessions of the simulated control service", () => {
  it("shows one row per session in order, each marked as simulated", async () => {
    serve(response());
    const all = rows(await panel());
    expect(all.map((row) => row.dataset.session)).toEqual(["sim-s01", "sim-s02", "sim-s03", "sim-s04"]);
    for (const row of all) {
      expect(row.querySelector("[data-provenance]")?.textContent).toBe("SIMULÉ");
    }
  });

  it("shows the start, the stop request, the end, its kind and the limits reached", async () => {
    serve(response());
    const row = rows(await panel())[0];
    expect(instant(cell(row, "started"))).toBe("2026-12-24T13:00:00Z");
    expect(instant(cell(row, "stop"))).toBe("2026-12-24T13:40:00Z");
    expect(instant(cell(row, "ended"))).toBe("2026-12-24T13:41:00Z");
    expect(cell(row, "kind").textContent).toBe("sur limite");
    expect(cell(row, "limits").textContent).toBe("risk.ledger.loss_budget, risk.ledger.open_risk");
  });

  it("never shows a session without a written end as finished", async () => {
    serve(response());
    const row = rows(await panel())[3];
    expect(cell(row, "ended").textContent).toBe("sans fin écrite");
    expect(cell(row, "kind").textContent).toBe("—");
    expect(cell(row, "limits").textContent).toBe("—");
    expect(cell(row, "stop").textContent).toBe("aucune demande écrite");
  });

  it("tells no limit reached apart from limits that were not read", async () => {
    serve(response());
    const all = rows(await panel());
    expect(cell(all[1], "kind").textContent).toBe("ordinaire");
    expect(cell(all[1], "limits").textContent).toBe("aucune");
    expect(cell(all[2], "kind").textContent).toBe("non constatée");
    expect(cell(all[2], "limits").textContent).toBe("inconnues");
  });

  it("names the limits touched during the session and those still active at its end, on two lines", async () => {
    serve(response());
    const all = rows(await panel());
    const lines = [...cell(all[0], "limits-lines").querySelectorAll("[data-line]")];
    expect(lines.map((line) => line.textContent)).toEqual([
      "Limites touchées pendant la session : risk.ledger.loss_budget, risk.ledger.open_risk, risk.ledger.loss_pause",
      "Limites encore actives à la fin : risk.ledger.loss_budget, risk.ledger.open_risk",
    ]);
  });

  it("keeps a limit lifted before the end among those touched", async () => {
    serve(
      response({
        sessions: [session("sim-s05", { ...ORDINARY, limits_touched: ["risk.ledger.loss_pause"] })],
      }),
    );
    const row = rows(await panel())[0];
    expect(cell(row, "kind").textContent).toBe("ordinaire");
    expect(cell(row, "touched").textContent).toBe("risk.ledger.loss_pause");
    expect(cell(row, "limits").textContent).toBe("aucune");
  });

  it("says unknown or none for the limits touched, never one for the other", async () => {
    serve(response());
    const all = rows(await panel());
    expect(cell(all[1], "touched").textContent).toBe("aucune");
    expect(cell(all[2], "touched").textContent).toBe("inconnues");
    expect(cell(all[3], "touched").textContent).toBe("—");
  });

  it.each<[SessionJournalProblem, string]>([
    ["BROKEN", "chaînage ou empreinte en écart"],
    ["TOO_LONG", "trop long pour être vérifié"],
    ["WITHHELD", "un contenu est retenu par la base"],
    ["UNREADABLE", "un événement de session n’est pas lisible"],
  ])("says why the journal gives no session: %s", async (problem, reason) => {
    serve(response({ availability: "UNKNOWN", problem, sessions: [] }));
    const el = await panel();
    expect(el.textContent).toContain(`Journal illisible : ${reason}. Aucune session n’est affichée.`);
    expect(rows(el)).toHaveLength(0);
  });

  it("says that no session is written when the journal was read", async () => {
    serve(response({ sessions: [] }));
    const el = await panel();
    expect(el.textContent).toContain("Aucune session écrite.");
  });

  it("says the reading is not deployed, with no session", async () => {
    serve(response({ availability: "NOT_DEPLOYED", sessions: [] }));
    const el = await panel();
    expect(el.textContent).toContain("Lecture non déployée");
    expect(el.textContent).not.toContain("Aucune session écrite.");
    expect(rows(el)).toHaveLength(0);
  });

  it("says the local API is unreachable, with no session", async () => {
    serve(undefined);
    renderApp("/simulation", operationalDataSource);
    const title = await screen.findByRole(
      "heading",
      { name: "Sessions du service simulé" },
      { timeout: 5000 },
    );
    const el = title.closest("section");
    if (!el) throw new Error("sessions panel not shown");
    await waitFor(() => expect(el.textContent).toContain("API locale injoignable."), { timeout: 5000 });
    expect(rows(el)).toHaveLength(0);
  });

  it("only reads: no field, button or link in the panel", async () => {
    serve(response());
    const el = await panel();
    expect(el.querySelectorAll("input, form, select, textarea, button, a[href]")).toHaveLength(0);
  });

  it("makes no request for sessions in the mock-up", async () => {
    serve(response());
    renderApp("/simulation");
    await screen.findByRole("heading", { level: 1, name: "Simulation" }, { timeout: 5000 });
    expect(screen.queryByRole("heading", { name: "Sessions du service simulé" })).toBeNull();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("has no axe violation", async () => {
    serve(response());
    await panel();
    expect(await axeViolations(screen.getByRole("main"))).toEqual([]);
  });
});
