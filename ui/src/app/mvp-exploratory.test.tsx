/**
 * Écran « Résultats exploratoires » du MVP (/lab/results), phase 1 : tests rouges, écrits avant l'écran.
 * 1. Lecture seule : aucun champ, formulaire, liste de choix, bouton ni lien dans le contenu de l'écran.
 * 2. Une ligne par résultat, dans l'ordre de la réponse : profondeur en jours de bourse, nombre de trades, provenance.
 * 3. Chaque ligne porte « non admissible », sans condition ; la note fixe en donne le motif ; rien n'est dit admissible.
 * 4. Une profondeur ou un nombre de trades inconnu s'affiche « inconnu », jamais 0.
 * 5. NOT_DEPLOYED : l'écran dit que la lecture n'est pas déployée ; échec : « API locale injoignable ».
 * 6. En maquette : aucune requête, des résultats d'exemple marqués « maquette ».
 */
import { screen, waitFor, within } from "@testing-library/react";
import type { ExploratoryResultsResponse, ExploratoryResultView, ResponseMeta } from "@/api/generated";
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
const NOTE = "Résultat exploratoire : ni mesure XM, ni preuve pour la porte statistique (ADR 0009).";
const FIRST = "01890a5d-ac96-774b-bcce-b302099a8060";
const SECOND = "01890a5d-ac96-774b-bcce-b302099a8062";

function result(id: string, over: Partial<ExploratoryResultView> = {}): ExploratoryResultView {
  return {
    result_id: id,
    experiment_id: "01890a5d-ac96-774b-bcce-b302099a8061",
    completed_at: "2026-12-07T18:00:00Z",
    status: "COMPLETED",
    decision: "INCONCLUSIVE",
    n_observations: 42,
    n_unit: "TRADES",
    trade_count: 42,
    depth_trading_days: 120,
    data_origins: ["EXTERNAL_HISTORICAL", "SIMULATED"],
    provenance: { origin: "SIMULATED", basis: "OWN" },
    admissibility: "NOT_ADMISSIBLE",
    ...over,
  };
}

function response(over: Partial<ExploratoryResultsResponse> = {}): ExploratoryResultsResponse {
  return {
    meta: META,
    availability: "AVAILABLE",
    results: [
      result(FIRST),
      result(SECOND, {
        status: "ABORTED",
        n_observations: 0,
        n_unit: "OBSERVATIONS",
        trade_count: null,
        depth_trading_days: null,
        data_origins: ["SIMULATED"],
      }),
    ],
    note: NOTE,
    ...over,
  };
}

const fetchMock = vi.fn();

function serve(body: ExploratoryResultsResponse | undefined) {
  fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
    const path = String(input).replace("/api/v1/", "");
    if (path !== "exploratory-results" || body === undefined) throw new TypeError("Failed to fetch");
    return new Response(JSON.stringify(body), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  });
  vi.stubGlobal("fetch", fetchMock);
}

async function page(source = operationalDataSource): Promise<HTMLElement> {
  renderApp("/lab/results", source);
  await screen.findByRole("heading", { level: 1, name: "Résultats exploratoires" }, { timeout: 5000 });
  await waitFor(() => expect(document.querySelectorAll("[data-skeleton]")).toHaveLength(0), {
    timeout: 5000,
  });
  return screen.getByRole("main");
}

async function rows(): Promise<HTMLElement[]> {
  const main = await page();
  await waitFor(() => expect(main.querySelectorAll("[data-result]").length).toBeGreaterThan(0), {
    timeout: 5000,
  });
  return [...main.querySelectorAll<HTMLElement>("[data-result]")];
}

function cell(row: HTMLElement, name: string): string {
  return row.querySelector(`[data-field='${name}']`)?.textContent ?? "";
}

afterEach(() => {
  fetchMock.mockReset();
  vi.unstubAllGlobals();
});

describe("/lab/results: read-only exploratory results", () => {
  it("has no input, form, select, text area, button or link in its content", async () => {
    serve(response());
    await rows();
    const main = screen.getByRole("main");
    expect(main.querySelectorAll("input, form, select, textarea, button, [role='button']")).toHaveLength(0);
    expect(main.querySelectorAll("[contenteditable], a[href]")).toHaveLength(0);
  });

  it("shows one row per result in the order of the response, with depth, trade count and provenance", async () => {
    serve(response());
    const all = await rows();
    expect(all.map((r) => r.dataset.result)).toEqual([FIRST, SECOND]);
    const first = all[0];
    if (!first) throw new Error("row not shown");
    expect(cell(first, "depth")).toContain("120");
    expect(cell(first, "depth")).toContain("jours de bourse");
    expect(cell(first, "trades")).toContain("42");
    expect(cell(first, "provenance")).toBe("simulé");
    expect(cell(first, "origins")).toContain("historique externe");
    expect(cell(first, "origins")).toContain("simulé");
  });

  it("marks every result not admissible and shows the fixed note", async () => {
    serve(response());
    const all = await rows();
    for (const row of all) expect(cell(row, "admissibility")).toBe("non admissible");
    expect(within(screen.getByRole("main")).getByText(NOTE)).toBeTruthy();
    // « admissible » n'apparaît jamais seul : chaque occurrence est précédée de « non ».
    const text = screen.getByRole("main").textContent ?? "";
    expect(text.match(/admissible/gi)?.length).toBe(text.match(/non admissible/gi)?.length);
  });

  it("names an unknown depth or trade count, never zero", async () => {
    serve(response());
    const second = (await rows())[1];
    if (!second) throw new Error("row not shown");
    expect(cell(second, "depth")).toBe("inconnue");
    expect(cell(second, "trades")).toBe("inconnu");
  });

  it("says the reading is not deployed, with no result", async () => {
    serve(response({ availability: "NOT_DEPLOYED", results: [] }));
    const main = await page();
    await within(main).findByText(/Lecture non déployée/, {}, { timeout: 5000 });
    expect(main.querySelectorAll("[data-result]")).toHaveLength(0);
  });

  it("says the local API is unreachable, with no result", async () => {
    serve(undefined);
    const main = await page();
    await within(main).findByText("API locale injoignable.", {}, { timeout: 5000 });
    expect(main.querySelectorAll("[data-result]")).toHaveLength(0);
  });

  it("makes no request in the mock-up and marks its example results", async () => {
    vi.stubGlobal("fetch", fetchMock);
    renderApp("/lab/results");
    await screen.findByRole("heading", { level: 1, name: "Résultats exploratoires" }, { timeout: 5000 });
    const main = screen.getByRole("main");
    await waitFor(() => expect(main.querySelectorAll("[data-result]").length).toBeGreaterThan(0));
    expect(within(main).getAllByText(/maquette/i).length).toBeGreaterThan(0);
    for (const row of main.querySelectorAll<HTMLElement>("[data-result]")) {
      expect(cell(row, "admissibility")).toBe("non admissible");
    }
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("has no axe violation", async () => {
    serve(response());
    await rows();
    expect(await axeViolations(document.body)).toEqual([]);
  });
});
