/**
 * Observation périodique du compte de démo A sur /system (OBS-CODE du propriétaire, codage seul) : plusieurs passages.
 * 1. Toujours historique : « dernière observation prouvée : il y a N », jamais « connecté » ni « à jour ».
 * 2. « Dernière observation prouvée » et « Dernière tentative » distinctes, jamais fusionnées ; une seule ligne si
 *    c'est le même passage.
 * 3. Une dernière tentative non prouvée dit « observation interrompue : seul le propriétaire relance », et la dernière
 *    observation prouvée antérieure reste affichée avec son âge.
 * 4. Au-delà de deux périodes plus 240 s : « en retard », sans cause devinée ; sans aucun passage : « aucune
 *    observation », jamais un zéro.
 * 5. Note permanente : un passage prouve le rattachement et la lisibilité du compte, pas une cotation vivante.
 * 6. « Lecture du solde validée » distincte de « Montant : non disponible ».
 * Les réponses sont typées par les types générés de l'API ; leur provenance est `SIMULATED`.
 */
import { screen, waitFor, within } from "@testing-library/react";
import type {
  ObservationPassView,
  ObservationResponse,
  ObservationSeriesView,
  ResponseMeta,
} from "@/api/generated";
import { operationalDataSource } from "@/data/operationalSource";
import { axeViolations } from "@/test/axe";
import { renderApp } from "@/test/render";

const META: ResponseMeta = {
  api_version: "v1",
  generated_at: "2026-12-20T11:05:00Z",
  database: "AVAILABLE",
  environment: "SIMULATION",
  read_only: true,
};
const TITLE = "Observation du compte de démo A (D11)";

function observedPass(started: string, ended: string, age: number): ObservationPassView {
  return {
    started_at: started,
    status: "OBSERVED",
    data_origin: "SIMULATED",
    report_file: `obs-a-${started.replace(/[-:]/g, "")}.json`,
    issue_file: `obs-a-${started.replace(/[-:]/g, "")}.issue.json`,
    report_sha256: "a".repeat(64),
    issue_sha256: "b".repeat(64),
    checksums: "NOT_PROVIDED",
    proof: "PROVEN",
    refusals: [],
    issue: { outcome: "terminé", exit_code: 0, started_at: started, ended_at: ended },
    read: {
      result: "OBSERVED",
      level: "BALANCE_READ",
      complete: true,
      attached: true,
      account_checked: true,
      balance_read: true,
      balance_amount: "non disponible",
      account: "compte de démo A",
      launcher_tier: null,
      launcher_reasons: [],
      observed_at: ended,
      age_seconds: age,
    },
  };
}

function attempt(started: string, over: Partial<ObservationPassView>): ObservationPassView {
  return {
    started_at: started,
    status: "INTERRUPTED",
    data_origin: null,
    report_file: null,
    issue_file: `obs-a-${started.replace(/[-:]/g, "")}.issue.json`,
    report_sha256: null,
    issue_sha256: "c".repeat(64),
    checksums: "NOT_PROVIDED",
    proof: null,
    refusals: [],
    issue: { outcome: "interrompu", exit_code: null, started_at: started, ended_at: started },
    read: null,
    ...over,
  };
}

const PROVEN = observedPass("2026-12-20T10:30:00Z", "2026-12-20T10:30:29Z", 2_071);

function seriesView(over: Partial<ObservationSeriesView>): ObservationSeriesView {
  return {
    period_minutes: 30,
    late_after_seconds: 3_840,
    max_passes: 20,
    passes_found: 1,
    passes_not_read: 0,
    files_out_of_pattern: 0,
    final_dir_entries: 2,
    archive_due: false,
    freshness: "FRESH",
    silence_seconds: 2_071,
    interrupted: false,
    latest_proven: PROVEN,
    latest_attempt: PROVEN,
    history: [PROVEN],
    ...over,
  };
}

function response(
  series: ObservationSeriesView | null,
  over: Partial<ObservationResponse> = {},
): ObservationResponse {
  return {
    meta: META,
    availability: "AVAILABLE",
    label: "observation historique, pas une connexion active",
    source: {
      name: "rapport d'observation local (D11)",
      data_origin: series?.latest_proven ? "SIMULATED" : null,
    },
    report_file: null,
    issue_file: null,
    report_sha256: null,
    issue_sha256: null,
    checksums: "NOT_PROVIDED",
    proof: null,
    refusals: [],
    issue: null,
    read: null,
    series,
    ...over,
  };
}

function serve(observation: ObservationResponse) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const path = String(input).replace("/api/v1/", "");
      if (path !== "observation") throw new TypeError("Failed to fetch");
      return new Response(JSON.stringify(observation), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }),
  );
}

async function panel(): Promise<HTMLElement> {
  renderApp("/system", operationalDataSource);
  await screen.findByRole("heading", { level: 1, name: /Services et intégrité/ }, { timeout: 5000 });
  await waitFor(() => expect(document.querySelectorAll("[data-skeleton]")).toHaveLength(0), {
    timeout: 5000,
  });
  return screen.findByRole("region", { name: TITLE }, { timeout: 5000 });
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("/system: periodic observation, several passes", () => {
  it("shows the latest proven observation as historical, with its end time, age and scope note", async () => {
    serve(response(seriesView({})));
    const region = await panel();
    const view = within(region);
    expect(await view.findByText("Dernière observation prouvée")).toBeTruthy();
    expect(view.getByText("Observation historique, pas une connexion active")).toBeTruthy();
    expect(
      view.getByText(
        "Un passage prouve le rattachement et la lisibilité du compte, pas une cotation vivante.",
      ),
    ).toBeTruthy();
    expect(region.querySelector('time[datetime="2026-12-20T10:30:29Z"]')).not.toBeNull();
    expect(view.getByText("il y a 34 min")).toBeTruthy();
    expect(view.getByText("Lecture complète")).toBeTruthy();
    expect(view.queryByText("Dernière tentative")).toBeNull(); // même passage : une seule ligne
    expect(region.textContent).not.toMatch(/connecté|À jour/);
  });

  it("keeps the validated balance read apart from the amount, never shown", async () => {
    serve(response(seriesView({})));
    const view = within(await panel());
    const balance = (await view.findByText("Lecture du solde validée")).closest("div");
    expect(balance?.textContent).toContain("oui");
    expect(view.getByText("Montant").closest("div")?.textContent).toContain("non disponible");
  });

  it("after an unproven last attempt says interrupted, and keeps the earlier proven observation with its age", async () => {
    const last = attempt("2026-12-20T11:00:00Z", {});
    serve(
      response(
        seriesView({
          passes_found: 2,
          interrupted: true,
          latest_attempt: last,
          history: [last, PROVEN],
        }),
      ),
    );
    const region = await panel();
    const view = within(region);
    expect(await view.findByText("Observation interrompue : seul le propriétaire relance")).toBeTruthy();
    expect(view.getByRole("alert").textContent).toContain("Observation interrompue");
    expect(view.getByText("Dernière tentative")).toBeTruthy();
    expect(view.getAllByText("interrompu").length).toBeGreaterThan(0);
    expect(view.getByText("Dernière observation prouvée")).toBeTruthy();
    expect(view.getByText("il y a 34 min")).toBeTruthy();
  });

  it("says late after two periods plus 240 s, without guessing the cause, and keeps the last proven", async () => {
    serve(response(seriesView({ freshness: "LATE", silence_seconds: 4_000 })));
    const view = within(await panel());
    expect(await view.findByText("Aucune observation prouvée depuis 66 min (période 30 min)")).toBeTruthy();
    expect(view.getByText(/boucle arrêtée, poste en veille ou en retard/)).toBeTruthy();
    expect(view.getByText("Dernière observation prouvée")).toBeTruthy();
  });

  it("without any pass says « aucune observation », never zero", async () => {
    serve(
      response(
        seriesView({
          passes_found: 0,
          freshness: "NONE",
          silence_seconds: null,
          latest_proven: null,
          latest_attempt: null,
          history: [],
        }),
      ),
    );
    const region = await panel();
    const view = within(region);
    expect(await view.findByText("Aucune observation")).toBeTruthy();
    expect(view.queryByText("Dernière observation prouvée")).toBeNull();
    expect(region.textContent).not.toMatch(/il y a 0|\b0 min\b/);
  });

  it("lists the recent passes newest first, with status, level and reasons, and the counters", async () => {
    const refused = attempt("2026-12-20T11:00:00Z", {
      status: "REFUSED",
      proof: "REFUSED",
      refusals: ["NAME_START_MISMATCH", "OUT_OF_ORDER"],
      issue: {
        outcome: "terminé",
        exit_code: 0,
        started_at: "2026-12-20T11:01:00Z",
        ended_at: "2026-12-20T11:01:29Z",
      },
    });
    const notLaunched = attempt("2026-12-20T10:00:00Z", {
      status: "NOT_LAUNCHED",
      issue: { outcome: "refusé", exit_code: null, started_at: null, ended_at: null },
    });
    serve(
      response(
        seriesView({
          passes_found: 25,
          passes_not_read: 5,
          files_out_of_pattern: 2,
          interrupted: true,
          latest_attempt: refused,
          history: [refused, PROVEN, notLaunched],
        }),
      ),
    );
    const view = within(await panel());
    const table = await view.findByRole("table", { name: /Derniers passages/ });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(3);
    expect(rows[0]?.textContent).toContain("refusé par le lecteur");
    expect(rows[0]?.textContent).toContain("nom différent du début réel du passage");
    expect(rows[0]?.textContent).toContain("heure de fin en recul");
    expect(rows[1]?.textContent).toContain("observé");
    expect(rows[2]?.textContent).toContain("non lancé (refus du lanceur)");
    expect(view.getByText("Passages trouvés").closest("div")?.textContent).toContain("25");
    expect(view.getByText("Non lus (au-delà des 20 plus récents)").closest("div")?.textContent).toContain(
      "5",
    );
    expect(view.getByText("Fichiers hors motif").closest("div")?.textContent).toContain("2");
    expect(view.getByText("Période attendue").closest("div")?.textContent).toContain("30 min");
  });

  it("shows an unreadable folder as unavailable with its reason, never as no observation", async () => {
    serve(response(null, { availability: "UNAVAILABLE", refusals: ["REPORTS_DIR_UNREADABLE"] }));
    const view = within(await panel());
    expect(await view.findByText(/dossier des passages illisible/)).toBeTruthy();
    expect(view.queryByText("Aucune observation")).toBeNull();
  });

  it("has no detectable accessibility violation", async () => {
    const last = attempt("2026-12-20T11:00:00Z", {});
    serve(response(seriesView({ interrupted: true, latest_attempt: last, history: [last, PROVEN] })));
    const region = await panel();
    await within(region).findByText("Dernière tentative");
    expect(await axeViolations(document.body)).toEqual([]);
  });
});
