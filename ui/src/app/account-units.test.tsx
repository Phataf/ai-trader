/**
 * Comptes et verrous (/accounts, option O1) : vue en lecture seule des unités A, B, C, R, Labo et du compte réel.
 * 1. O1-e : aucun champ, formulaire, liste de choix ni bouton dans le contenu de l'écran.
 * 2. Les unités suivent l'ordre de la réponse ; le compte réel est « Verrouillé », avec ses huit motifs : le verrou de
 *    code « s'applique », les autres « non évalué », jamais « satisfait » ; aucune procédure n'est citée.
 * 3. Déclaration, par correspondance exacte avec /accounts : « déclaré », « non déclaré », et « inconnue » quand
 *    /accounts échoue ou que la déclaration n'a pas été lue — jamais « non déclaré » sans lecture.
 * 4. Budget « non disponible », mandat « inconnu » : aucune valeur inventée, aucun montant.
 * 5. Échec de /account-units : l'écran le dit, sans aucune unité ; en maquette, aucune requête et aucune unité fictive.
 * Les réponses sont typées par les types générés de l'API ; aucune provenance XM.
 */
import { screen, waitFor, within } from "@testing-library/react";
import type {
  AccountsResponse,
  AccountUnitsResponse,
  AccountUnitView,
  AccountView,
  Availability,
  ResponseMeta,
} from "@/api/generated";
import { operationalDataSource } from "@/data/operationalSource";
import { axeViolations } from "@/test/axe";
import { renderApp } from "@/test/render";

const META: ResponseMeta = {
  api_version: "v1",
  generated_at: "2026-12-20T21:00:00Z",
  database: "AVAILABLE",
  environment: "SIMULATION",
  read_only: true,
};
const NOTE =
  "La qualification n'est pas exigée par le contrôle aujourd'hui ; elle est affichée, pas appliquée.";
const MOTIVES = [
  "CODE_LOCK",
  "REAL_CONFIG",
  "REAL_DOCUMENT",
  "ACCOUNT_PASSWORD",
  "INSTANCE_MODE",
  "REAL_MANDATE",
  "GLOBAL_LOSS_BUDGET",
  "STATISTICAL_GATE",
] as const;
const QUALIFICATION = (["Q1", "Q2", "Q3", "Q4", "Q5", "Q6", "Q7"] as const).map((criterion) => ({
  criterion,
  state: "NOT_EVALUATED" as const,
}));

function unit(
  account_ref: string | null,
  role: AccountUnitView["role"],
  over: Partial<AccountUnitView> = {},
): AccountUnitView {
  return {
    account_ref,
    role,
    in_performance_view: role.startsWith("COMPARISON"),
    observation: "NOT_DEPLOYED",
    qualification: QUALIFICATION,
    mandate_state: "UNKNOWN",
    real_lock: null,
    budget_consumed: null,
    ...over,
  };
}

const UNITS: AccountUnitsResponse = {
  meta: META,
  note: NOTE,
  units: [
    unit("xm-demo-a", "COMPARISON_A", { observation: "OBSERVED" }),
    unit("xm-demo-b", "COMPARISON_B"),
    unit("xm-demo-c", "COMPARISON_C"),
    unit("xm-demo-r", "ACCEPTANCE"),
    unit("xm-demo-lab", "RESEARCH"),
    unit(null, "REAL", {
      real_lock: {
        locked: true,
        motives: MOTIVES.map((motive) => ({
          motive,
          state: motive === "CODE_LOCK" ? ("APPLIES" as const) : ("NOT_EVALUATED" as const),
        })),
      },
    }),
  ],
};

function account(ref: string, declared: boolean): AccountView {
  return {
    account_ref: ref,
    declared: declared
      ? {
          account_ref: ref,
          approach: "DETERMINISTIC",
          account_type: "ULTRA_LOW_STANDARD",
          account_type_status: "DECLARED_BY_OWNER",
        }
      : null,
    snapshot: {
      availability: "NOT_DEPLOYED",
      captured_at: null,
      server_time: null,
      age_seconds: null,
      currency: null,
      balance: null,
      equity: null,
      margin: null,
      free_margin: null,
      margin_mode: null,
      terminal_connected: null,
      trade_allowed: null,
      open_positions: null,
      source: { name: "tia.account_snapshot_latest", data_origin: null },
    },
    server_clock: {
      availability: "NOT_DEPLOYED",
      measured_at: null,
      offset_seconds: null,
      source: { name: "tia.server_clock", data_origin: null },
    },
  };
}

function accounts(declaredAvailability: Availability = "AVAILABLE"): AccountsResponse {
  return {
    meta: META,
    declared_availability: declaredAvailability,
    stale_after_seconds: 300,
    // A déclaré ; B présent sans déclaration ; les autres absents.
    accounts: [account("xm-demo-a", true), account("xm-demo-b", false)],
  };
}

const fetchMock = vi.fn();

function serve(routes: { "account-units"?: AccountUnitsResponse; accounts?: AccountsResponse }) {
  fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
    const path = String(input).replace("/api/v1/", "") as keyof typeof routes;
    const body = routes[path];
    if (body === undefined) throw new TypeError("Failed to fetch");
    return new Response(JSON.stringify(body), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  });
  vi.stubGlobal("fetch", fetchMock);
}

async function page(): Promise<HTMLElement> {
  renderApp("/accounts", operationalDataSource);
  await screen.findByRole("heading", { level: 1, name: "Comptes et verrous" }, { timeout: 5000 });
  await waitFor(() => expect(document.querySelectorAll("[data-skeleton]")).toHaveLength(0), {
    timeout: 5000,
  });
  return screen.getByRole("main");
}

async function cards(): Promise<HTMLElement[]> {
  const main = await page();
  await within(main).findByText(NOTE, {}, { timeout: 5000 });
  return [...main.querySelectorAll<HTMLElement>("article[data-unit]")];
}

function card(all: HTMLElement[], role: string): HTMLElement {
  const found = all.find((c) => c.dataset.unit === role);
  if (!found) throw new Error(`unit ${role} not shown`);
  return found;
}

function declarationOf(c: HTMLElement): string {
  return within(c).getByText("Déclaration").closest("div")?.querySelector("dd")?.textContent ?? "";
}

afterEach(() => {
  fetchMock.mockReset();
  vi.unstubAllGlobals();
});

describe("/accounts: read-only account units", () => {
  it("has no input, form, select, text area or button in its content (O1-e)", async () => {
    serve({ "account-units": UNITS, accounts: accounts() });
    await cards();
    const main = screen.getByRole("main");
    expect(main.querySelectorAll("input, form, select, textarea, button, [role='button']")).toHaveLength(0);
    expect(main.querySelectorAll("[contenteditable], a[href]")).toHaveLength(0);
  });

  it("shows A, B, C, R, lab and the real line in the order of the response, with the fixed note", async () => {
    serve({ "account-units": UNITS, accounts: accounts() });
    const all = await cards();
    expect(all.map((c) => c.dataset.unit)).toEqual([
      "COMPARISON_A",
      "COMPARISON_B",
      "COMPARISON_C",
      "ACCEPTANCE",
      "RESEARCH",
      "REAL",
    ]);
    expect(all.map((c) => c.querySelector("h3")?.textContent)).toEqual([
      "xm-demo-a",
      "xm-demo-b",
      "xm-demo-c",
      "xm-demo-r",
      "xm-demo-lab",
      "Compte réel",
    ]);
    expect(
      within(card(all, "ACCEPTANCE")).getByText("Vue des performances").closest("div")?.textContent,
    ).toContain("exclue");
    expect(within(card(all, "COMPARISON_A")).getByText("observé")).toBeTruthy();
    expect(within(card(all, "COMPARISON_B")).getByText("non déployée")).toBeTruthy();
  });

  it("shows the real line locked, the code lock applying and every other motive not evaluated", async () => {
    serve({ "account-units": UNITS, accounts: accounts() });
    const real = card(await cards(), "REAL");
    const view = within(real);
    expect(view.getByText("Verrouillé")).toBeTruthy();
    const rows = within(
      view.getByRole("table", { name: "Motifs du verrouillage du compte réel" }),
    ).getAllByRole("row");
    expect(rows).toHaveLength(1 + MOTIVES.length);
    expect(rows[1]?.textContent).toContain("Verrou de code");
    expect(rows[1]?.textContent).toContain("s'applique");
    for (const row of rows.slice(2)) expect(row.textContent).toContain("non évalué");
    expect(real.textContent).not.toMatch(/satisfait|déverrouill|procédure|unlock/i);
    expect(view.getByText("Déclaration").closest("div")?.textContent).toContain("sans objet");
    // Seule la ligne réelle porte un verrou.
    expect(screen.getAllByText("Verrouillé")).toHaveLength(1);
  });

  it("matches the declaration exactly against /accounts: declared, not declared", async () => {
    serve({ "account-units": UNITS, accounts: accounts() });
    const all = await cards();
    await waitFor(() => expect(declarationOf(card(all, "COMPARISON_A"))).toBe("déclaré"));
    expect(declarationOf(card(all, "COMPARISON_B"))).toBe("non déclaré");
    expect(declarationOf(card(all, "COMPARISON_C"))).toBe("non déclaré");
    expect(declarationOf(card(all, "RESEARCH"))).toBe("non déclaré");
  });

  it("says unknown, never not declared, when /accounts fails", async () => {
    serve({ "account-units": UNITS });
    const all = await cards();
    await waitFor(() =>
      expect(fetchMock.mock.calls.some(([url]) => String(url).endsWith("/accounts"))).toBe(true),
    );
    for (const c of all.filter((x) => x.dataset.unit !== "REAL")) expect(declarationOf(c)).toBe("inconnue");
    expect(screen.queryByText("non déclaré")).toBeNull();
  });

  it("says unknown when the declaration file was not read", async () => {
    serve({ "account-units": UNITS, accounts: accounts("UNAVAILABLE") });
    const all = await cards();
    await waitFor(() => expect(declarationOf(card(all, "COMPARISON_A"))).toBe("inconnue"));
    expect(screen.queryByText("non déclaré")).toBeNull();
    expect(screen.queryByText("déclaré")).toBeNull();
  });

  it("names unknown values and shows no amount", async () => {
    serve({ "account-units": UNITS, accounts: accounts() });
    const all = await cards();
    for (const c of all) {
      expect(within(c).getByText("Budget consommé").closest("div")?.textContent).toContain("non disponible");
      expect(within(c).getByText("Mandat").closest("div")?.textContent).toContain("inconnu");
      expect(c.textContent).not.toMatch(/\d[\d\s]*[,.]\d{2}|USD|\$|€/);
    }
    for (const c of all.filter((x) => x.dataset.unit !== "REAL")) {
      expect(within(c).getAllByText("non évalué")).toHaveLength(QUALIFICATION.length);
    }
  });

  it("says the read failed and shows no unit when /account-units is unreachable", async () => {
    serve({ accounts: accounts() });
    const main = await page();
    expect(await within(main).findByText(/injoignable/, {}, { timeout: 5000 })).toBeTruthy();
    expect(main.querySelectorAll("article[data-unit]")).toHaveLength(0);
    expect(main.textContent).not.toContain("Verrouillé");
  });

  it("in mock mode calls no API and shows no fictitious unit", async () => {
    vi.stubGlobal("fetch", fetchMock);
    renderApp("/accounts");
    const main = await screen.findByRole("main");
    expect(
      await within(main).findByText(
        "Cette vue lit seulement l'API locale, en mode opérationnel. La maquette n'en donne aucune version fictive.",
      ),
    ).toBeTruthy();
    expect(main.querySelectorAll("article[data-unit]")).toHaveLength(0);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("has no accessibility violation", async () => {
    serve({ "account-units": UNITS, accounts: accounts() });
    await cards();
    expect(await axeViolations(document.body)).toEqual([]);
  });
});
