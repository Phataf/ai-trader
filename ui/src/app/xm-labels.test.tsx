/**
 * Provenance et fraîcheur dites partout en mode opérationnel :
 * - vue d'ensemble : un compte sans relevé dit « aucune donnée XM », sans chiffre ;
 * - vues sans source opérationnelle (et reste de /lab) : « aucune donnée XM » dit explicitement ;
 * - /lab : chaque séance simulée donne l'heure de sa dernière clôture (UTC), seule date que porte une séance ; sans
 *   trade fermé, « aucun trade fermé », jamais une date inventée.
 */
import { screen, waitFor, within } from "@testing-library/react";
import type {
  AccountsResponse,
  ResponseMeta,
  SimulatedSessionView,
  SimulationsResponse,
} from "@/api/generated";
import { operationalDataSource } from "@/data/operationalSource";
import { renderApp } from "@/test/render";

const META: ResponseMeta = {
  api_version: "v1",
  generated_at: "2026-12-18T09:00:00Z",
  database: "AVAILABLE",
  environment: "SIMULATION",
  read_only: true,
};
const NO_XM_VIEW = "Aucune donnée XM n'est lue par cette vue.";
const NO_XM_ACCOUNT = "Aucune donnée XM n'est lue pour ce compte.";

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

afterEach(() => {
  vi.unstubAllGlobals();
});

/* ------------------------------------------------------------ Vue d'ensemble */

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

describe("account without any snapshot", () => {
  it("says « aucune donnée XM » for the account, next to « Aucune donnée », with no figure", async () => {
    serve({ accounts: accountsWithoutSnapshot() });
    renderApp("/", operationalDataSource);
    const card = await screen.findByRole("article", { name: "xm-demo-a" }, { timeout: 5000 });
    expect(within(card).getByText(NO_XM_ACCOUNT)).toBeTruthy();
    expect(
      within(card).getByText("Aucune donnée : aucun relevé du compte n'a encore été enregistré."),
    ).toBeTruthy();
    expect(within(card).queryByText(/\d+,\d{2}/)).toBeNull();
  });
});

/* ------------------------------------------------------- Vues sans source */

describe("views without an operational source", () => {
  it.each([
    "/traders",
    "/trading",
    "/decisions",
    "/conversation",
    "/intelligence",
    "/models",
    "/costs",
    "/audit",
  ])("say « aucune donnée XM » on %s", async (url) => {
    serve({});
    renderApp(url, operationalDataSource);
    const notes = await screen.findAllByText(NO_XM_VIEW, {}, { timeout: 5000 });
    expect(notes.length).toBeGreaterThan(0);
  });

  it("says it for the rest of /lab, which has no operational source", async () => {
    serve({});
    renderApp("/lab", operationalDataSource);
    const rest = await screen.findByRole(
      "region",
      { name: "Expériences, stratégies et connaissances" },
      { timeout: 5000 },
    );
    expect(within(rest).getByText(NO_XM_VIEW)).toBeTruthy();
  });
});

/* --------------------------------------------------- /lab : dernière clôture */

function session(changes: Partial<SimulatedSessionView> = {}): SimulatedSessionView {
  return {
    file: "s-001.json",
    header: "session simulée — aucune stratégie qualifiée, aucune mesure XM",
    data_origin: "SIMULATED",
    seed: 7,
    symbol: "EURUSD",
    timeframe: "M5",
    bar_count: 288,
    strategies: [{ strategy_id: "trend-breakout", version: "1.0.0" }],
    intents: 4,
    signed: 3,
    sent: 2,
    refusals: [],
    // The later close comes first: the column shows the latest close, not the first trade's.
    trades: [
      {
        strategy_id: "trend-breakout",
        side: "BUY",
        opened_at: "2026-12-08T11:00:00Z",
        closed_at: "2026-12-08T11:30:00Z",
        exit_reason: "STOP",
        r_multiple: "-1.00",
      },
      {
        strategy_id: "trend-breakout",
        side: "BUY",
        opened_at: "2026-12-08T10:00:00Z",
        closed_at: "2026-12-08T10:30:00Z",
        exit_reason: "TARGET",
        r_multiple: "2.00",
      },
    ],
    trade_count: 2,
    total_r: "1.00",
    max_drawdown_r: "1.00",
    open_positions: 0,
    limits: [],
    ...changes,
  };
}

function simulations(sessions: SimulatedSessionView[]): SimulationsResponse {
  return {
    meta: META,
    availability: "AVAILABLE",
    source: { name: "var/simulated-sessions", data_origin: "SIMULATED" },
    max_files: 50,
    max_file_bytes: 262144,
    sessions,
    refused: [],
    unread_files: 0,
    ignored_entries: 0,
  };
}

async function sessionsTable() {
  await screen.findByRole("heading", { level: 1, name: /AI Research Lab/ }, { timeout: 5000 });
  await waitFor(() => expect(document.querySelectorAll("[data-skeleton]")).toHaveLength(0), {
    timeout: 5000,
  });
  const panel = await screen.findByRole("region", { name: "Séances simulées" }, { timeout: 5000 });
  return within(panel).findByRole("table", { name: "Séances simulées" }, { timeout: 5000 });
}

describe("/lab: time of each session's last close", () => {
  it("shows the latest close of each session in UTC", async () => {
    serve({ simulations: simulations([session()]) });
    renderApp("/lab", operationalDataSource);
    const table = await sessionsTable();
    expect(
      within(table).getByRole("columnheader", { name: "Dernière clôture (heure simulée)" }),
    ).toBeTruthy();
    const row = within(table).getByRole("row", { name: /s-001\.json/ });
    expect(row.querySelector('time[datetime="2026-12-08T11:30:00Z"]')).not.toBeNull();
    expect(row.querySelector('time[datetime="2026-12-08T10:30:00Z"]')).toBeNull();
    expect(within(row).getByText(/UTC/)).toBeTruthy();
  });

  it("says the report's freshness is unknown: a simulated close time is never a freshness", async () => {
    serve({ simulations: simulations([session()]) });
    renderApp("/lab", operationalDataSource);
    const table = await sessionsTable();
    const panel = screen.getByRole("region", { name: "Séances simulées" });
    expect(within(panel).getByText(/Fraîcheur du rapport inconnue/)).toBeTruthy();
    expect(within(panel).getByText(/heure simulée, jamais une fraîcheur/)).toBeTruthy();
    const row = within(table).getByRole("row", { name: /s-001\.json/ });
    expect(within(row).queryByText(/Lu à|fraîcheur/i)).toBeNull();
  });

  it("says « aucun trade fermé » for a session without any closed trade, never a date", async () => {
    serve({
      simulations: simulations([
        session({ file: "s-vide.json", trades: [], trade_count: 0, total_r: "0.00", max_drawdown_r: "0.00" }),
      ]),
    });
    renderApp("/lab", operationalDataSource);
    const table = await sessionsTable();
    const row = within(table).getByRole("row", { name: /s-vide\.json/ });
    expect(within(row).getByText("aucun trade fermé")).toBeTruthy();
    expect(row.querySelector("time")).toBeNull();
  });
});
