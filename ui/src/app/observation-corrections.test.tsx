/**
 * Observation périodique, contrat d'écriture de la boucle v1.3 : l'issue est le marqueur de fin.
 * 1. Rapport seul dans le délai de publication : « publication en cours », sans alerte d'interruption, la dernière
 *    observation prouvée gardée ; jamais « observé ».
 * 2. Rapport seul au-delà du délai : « preuve absente », motif « anomalie : issue absente », alerte d'interruption.
 * 3. Issue lisible mais hors format : motif « issue non conforme », jamais « preuve absente » seule.
 * 4. Dossier final proche de la limite : « archivage à prévoir » avec le nombre d'entrées, bien avant le refus.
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
const STARTED = "2026-12-20T10:30:00Z";
const ENDED = "2026-12-20T10:30:29Z";
const LAST = "2026-12-20T11:00:00Z";

const PROVEN: ObservationPassView = {
  started_at: STARTED,
  status: "OBSERVED",
  data_origin: "SIMULATED",
  report_file: "obs-a-20261220T103000Z.json",
  issue_file: "obs-a-20261220T103000Z.issue.json",
  report_sha256: "a".repeat(64),
  issue_sha256: "b".repeat(64),
  checksums: "NOT_PROVIDED",
  proof: "PROVEN",
  refusals: [],
  issue: { outcome: "terminé", exit_code: 0, started_at: STARTED, ended_at: ENDED },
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
    observed_at: ENDED,
    age_seconds: 2_071,
  },
};

function reportAlone(over: Partial<ObservationPassView>): ObservationPassView {
  return {
    started_at: LAST,
    status: "PUBLISHING",
    data_origin: "SIMULATED",
    report_file: "obs-a-20261220T110000Z.json",
    issue_file: null,
    report_sha256: "c".repeat(64),
    issue_sha256: null,
    checksums: "NOT_PROVIDED",
    proof: null,
    refusals: [],
    issue: null,
    read: null,
    ...over,
  };
}

function seriesView(over: Partial<ObservationSeriesView>): ObservationSeriesView {
  return {
    period_minutes: 30,
    late_after_seconds: 3_840,
    max_passes: 20,
    passes_found: 2,
    passes_not_read: 0,
    files_out_of_pattern: 0,
    final_dir_entries: 3,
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

function response(series: ObservationSeriesView): ObservationResponse {
  return {
    meta: META,
    availability: "AVAILABLE",
    label: "observation historique, pas une connexion active",
    source: { name: "rapport d'observation local (D11)", data_origin: "SIMULATED" },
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

describe("/system: periodic observation, write contract v1.3", () => {
  it("shows a report alone within the grace as publishing, without the interruption alert", async () => {
    const last = reportAlone({});
    serve(response(seriesView({ latest_attempt: last, history: [last, PROVEN] })));
    const region = await panel();
    const view = within(region);
    expect(await view.findByText("Publication en cours")).toBeTruthy();
    expect(view.getAllByText("publication en cours").length).toBeGreaterThan(0);
    expect(view.queryByText("Observation interrompue : seul le propriétaire relance")).toBeNull();
    expect(view.queryByRole("alert")).toBeNull();
    expect(view.getByText("Dernière observation prouvée")).toBeTruthy();
    expect(view.getByText("il y a 34 min")).toBeTruthy();
    expect(region.textContent).not.toMatch(/connecté|À jour/);
  });

  it("shows a report alone beyond the grace as an anomaly, issue missing, with the alert", async () => {
    const last = reportAlone({ status: "PROOF_ABSENT", proof: "ABSENT", refusals: ["ISSUE_MISSING"] });
    serve(response(seriesView({ interrupted: true, latest_attempt: last, history: [last, PROVEN] })));
    const view = within(await panel());
    expect(await view.findByText("Observation interrompue : seul le propriétaire relance")).toBeTruthy();
    expect(view.getAllByText("anomalie : issue absente").length).toBeGreaterThan(0);
    expect(view.getAllByText("preuve absente").length).toBeGreaterThan(0);
    expect(view.queryByText("Publication en cours")).toBeNull();
  });

  it("names a readable but non-conforming issue by its own reason", async () => {
    const last = reportAlone({
      status: "REFUSED",
      proof: "REFUSED",
      issue_file: "obs-a-20261220T110000Z.issue.json",
      issue_sha256: "d".repeat(64),
      refusals: ["ISSUE_INVALID"],
    });
    serve(response(seriesView({ interrupted: true, latest_attempt: last, history: [last, PROVEN] })));
    const view = within(await panel());
    expect((await view.findAllByText("issue non conforme")).length).toBeGreaterThan(0);
    expect(view.getAllByText("refusé par le lecteur").length).toBeGreaterThan(0);
  });

  it("announces archiving with the entry count well before the limit, and hides it below", async () => {
    serve(response(seriesView({ final_dir_entries: 3_012, archive_due: true })));
    const region = await panel();
    const view = within(region);
    expect(await view.findByText("Archivage à prévoir")).toBeTruthy();
    expect(region.textContent).toContain("3012 entrées dans le dossier final");
    expect(view.getByText("Entrées du dossier final").closest("div")?.textContent).toContain("3012");
    expect(await axeViolations(document.body)).toEqual([]);
  });

  it("shows no archiving notice below the alert threshold", async () => {
    serve(response(seriesView({})));
    const view = within(await panel());
    expect(await view.findByText("Dernière observation prouvée")).toBeTruthy();
    expect(view.queryByText("Archivage à prévoir")).toBeNull();
    expect(view.getByText("Entrées du dossier final").closest("div")?.textContent).toContain("3");
  });
});
