/**
 * Séances simulées dans /lab (mode opérationnel) et compte A sans relevé.
 * - /lab lit seulement /api/v1/simulations ; la mention « séance simulée — aucune mesure XM » reste visible ; une
 *   séance validée montre ses R ; un fichier refusé montre son nom et un code, jamais un chiffre ; au-delà de la
 *   limite, « N fichiers non lus » ; le reste du laboratoire reste « non disponible ».
 * - Compte A : sans relevé, « Aucune donnée : aucun relevé du compte n'a encore été enregistré », sans chiffre.
 */
import { screen, waitFor, within } from "@testing-library/react";
import type {
  AccountsResponse,
  ResponseMeta,
  SimulatedSessionView,
  SimulationsResponse,
} from "@/api/generated";
import { operationalDataSource } from "@/data/operationalSource";
import { axeViolations } from "@/test/axe";
import { renderApp } from "@/test/render";

const META: ResponseMeta = {
  api_version: "v1",
  generated_at: "2026-12-18T09:00:00Z",
  database: "AVAILABLE",
  environment: "SIMULATION",
  read_only: true,
};
const HEADER = "session simulée — aucune stratégie qualifiée, aucune mesure XM";

function session(changes: Partial<SimulatedSessionView> = {}): SimulatedSessionView {
  return {
    file: "s-001.json",
    header: HEADER,
    data_origin: "SIMULATED",
    seed: 7,
    symbol: "EURUSD",
    timeframe: "M5",
    bar_count: 288,
    strategies: [{ strategy_id: "trend-breakout", version: "1.0.0" }],
    intents: 4,
    signed: 3,
    sent: 2,
    refusals: [{ rule: "max-positions", count: 1 }],
    trades: [
      {
        strategy_id: "trend-breakout",
        side: "BUY",
        opened_at: "2026-12-08T10:00:00Z",
        closed_at: "2026-12-08T10:30:00Z",
        exit_reason: "TARGET",
        r_multiple: "2.00",
      },
      {
        strategy_id: "trend-breakout",
        side: "BUY",
        opened_at: "2026-12-08T11:00:00Z",
        closed_at: "2026-12-08T11:30:00Z",
        exit_reason: "STOP",
        r_multiple: "-1.00",
      },
    ],
    trade_count: 2,
    total_r: "1.00",
    max_drawdown_r: "1.00",
    open_positions: 0,
    limits: ["courtier factice : exécution au prix du tick, sans glissement ni requote"],
    ...changes,
  };
}

function simulations(changes: Partial<SimulationsResponse> = {}): SimulationsResponse {
  return {
    meta: META,
    availability: "AVAILABLE",
    source: { name: "var/simulated-sessions", data_origin: "SIMULATED" },
    max_files: 50,
    max_file_bytes: 262144,
    sessions: [session()],
    refused: [],
    unread_files: 0,
    ignored_entries: 0,
    ...changes,
  };
}

function serve(bodies: Record<string, unknown>) {
  const fetcher = vi.fn(async (input: RequestInfo | URL) => {
    const path = String(input).replace("/api/v1/", "");
    if (!(path in bodies)) throw new TypeError("Failed to fetch");
    return new Response(JSON.stringify(bodies[path]), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  });
  vi.stubGlobal("fetch", fetcher);
  return fetcher;
}

async function openLab() {
  const utils = renderApp("/lab", operationalDataSource);
  await screen.findByRole("heading", { level: 1, name: /AI Research Lab/ }, { timeout: 5000 });
  await waitFor(() => expect(document.querySelectorAll("[data-skeleton]")).toHaveLength(0), {
    timeout: 5000,
  });
  return utils;
}

const sessionsPanel = () => screen.findByRole("region", { name: "Séances simulées" }, { timeout: 5000 });
const MOCK = /Maquette — données fictives|exp-0|Fed : ton/;

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("/lab in operational mode", () => {
  it("shows each validated session in R, marked simulated, read only from /simulations", async () => {
    const fetcher = serve({ simulations: simulations() });
    await openLab();
    const panel = await sessionsPanel();
    const table = await within(panel).findByRole("table", { name: "Séances simulées" }, { timeout: 5000 });
    const row = within(table).getByRole("row", { name: /s-001\.json/ });
    expect(within(row).getByText("EURUSD · M5")).toBeTruthy();
    expect(within(row).getByText("+1,00 R")).toBeTruthy();
    expect(within(row).getByText("1,00 R")).toBeTruthy();
    expect(within(panel).getByText(/var\/simulated-sessions/)).toBeTruthy();
    expect(screen.getAllByText(/séance simulée — aucune mesure XM/i).length).toBeGreaterThan(0);
    const paths = fetcher.mock.calls.map(([input]) => String(input).replace("/api/v1/", ""));
    // Le bandeau d'environnement de l'application lit /environment sur chaque écran ; rien d'autre que /simulations ici.
    expect(new Set(paths.filter((p) => p !== "environment"))).toEqual(new Set(["simulations"]));
    expect(screen.queryByText(MOCK)).toBeNull();
  });

  it("keeps the rest of the lab « non disponible »", async () => {
    serve({ simulations: simulations() });
    await openLab();
    const rest = await screen.findByRole("region", { name: "Expériences, stratégies et connaissances" });
    expect(within(rest).getByText(/Non disponible : aucune source opérationnelle/)).toBeTruthy();
  });

  it("shows a refused file by its name and a reason, never a figure", async () => {
    serve({
      simulations: simulations({
        sessions: [],
        refused: [
          { file: "b.json", reason: "NOT_SIMULATED_ORIGIN" },
          { file: null, reason: "BAD_NAME" },
        ],
      }),
    });
    await openLab();
    const panel = await sessionsPanel();
    const refused = await within(panel).findByRole("table", { name: "Fichiers refusés" }, { timeout: 5000 });
    expect(within(refused).getByText("b.json")).toBeTruthy();
    expect(within(refused).getByText(/provenance autre que SIMULATED/)).toBeTruthy();
    expect(within(refused).getByText("nom non affiché")).toBeTruthy();
    expect(within(refused).queryByText(/\d/)).toBeNull();
    expect(within(panel).queryByRole("table", { name: "Séances simulées" })).toBeNull();
  });

  it("says how many files were left unread, never a silent truncation", async () => {
    serve({ simulations: simulations({ unread_files: 3, ignored_entries: 2 }) });
    await openLab();
    const panel = await sessionsPanel();
    expect(await within(panel).findByText(/3 fichiers non lus/, {}, { timeout: 5000 })).toBeTruthy();
    expect(within(panel).getByText(/2 autres entrées ignorées/)).toBeTruthy();
  });

  it.each([
    ["NOT_DEPLOYED", "aucun répertoire configuré", "Aucun dossier de séances : non configuré ou absent."],
    ["AVAILABLE", "var/simulated-sessions", "Aucune séance simulée."],
  ] as const)("says why there is none (%s)", async (availability, name, sentence) => {
    serve({
      simulations: simulations({ availability, sessions: [], source: { name, data_origin: "SIMULATED" } }),
    });
    await openLab();
    const panel = await sessionsPanel();
    expect(await within(panel).findByText(sentence, {}, { timeout: 5000 })).toBeTruthy();
    expect(within(panel).queryByRole("table")).toBeNull();
  });

  it("shows an unreachable API as unavailable, with no session and no mock content", async () => {
    serve({});
    await openLab();
    const panel = await sessionsPanel();
    expect(await within(panel).findByText(/API locale injoignable/, {}, { timeout: 5000 })).toBeTruthy();
    expect(within(panel).queryByRole("table")).toBeNull();
    expect(screen.queryByText(MOCK)).toBeNull();
  });

  it("has no detectable accessibility violation", async () => {
    serve({
      simulations: simulations({ refused: [{ file: "b.json", reason: "INCONSISTENT" }], unread_files: 1 }),
    });
    const { container } = await openLab();
    await within(await sessionsPanel()).findByRole("table", { name: "Séances simulées" }, { timeout: 5000 });
    expect(await axeViolations(container)).toEqual([]);
  }, 20_000);
});

/* ---------------------------------------------------------------- Compte A */

function accountsWithoutSnapshot(): AccountsResponse {
  return {
    meta: META,
    declared_availability: "AVAILABLE",
    stale_after_seconds: 300,
    accounts: [
      {
        account_ref: "xm-demo-a",
        declared: {
          account_ref: "xm-demo-a",
          approach: "DETERMINISTIC",
          account_type: "ULTRA_LOW_STANDARD",
          account_type_status: "DECLARED_BY_OWNER",
        },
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
      },
    ],
  };
}

describe("account A without any snapshot", () => {
  it("says « Aucune donnée » explicitly, with no figure and no example", async () => {
    serve({ accounts: accountsWithoutSnapshot() });
    renderApp("/", operationalDataSource);
    const card = await screen.findByRole("article", { name: "xm-demo-a" }, { timeout: 5000 });
    expect(
      within(card).getByText("Aucune donnée : aucun relevé du compte n'a encore été enregistré."),
    ).toBeTruthy();
    expect(within(card).queryByText(/Solde|Équité|Marge/)).toBeNull();
    expect(within(card).queryByText(/\d+,\d{2}/)).toBeNull();
  });
});
