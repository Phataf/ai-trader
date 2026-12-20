/**
 * Rapport d'observation D11 sur /system (RACCORD-A du propriétaire, 2026-12-20) : une observation historique.
 * 1. Libellé permanent « observation historique, pas une connexion active », quel que soit l'état.
 * 2. Les niveaux ne s'affichent que si le rapport est prouvé par son issue ; sinon « preuve absente » ou « rapport
 *    refusé », sans niveau et jamais « Observé ».
 * 3. L'heure affichée est l'heure de fin de l'issue ; la fraîcheur est l'âge depuis elle.
 * 4. « Lecture du solde validée » est distincte de « Montant : non disponible ».
 * Les réponses ci-dessous sont typées par les types générés de l'API ; leur provenance est `SIMULATED`.
 */
import { screen, waitFor, within } from "@testing-library/react";
import type { ObservationResponse, ResponseMeta } from "@/api/generated";
import { operationalDataSource } from "@/data/operationalSource";
import { axeViolations } from "@/test/axe";
import { renderApp } from "@/test/render";

const META: ResponseMeta = {
  api_version: "v1",
  generated_at: "2026-12-20T05:00:00Z",
  database: "AVAILABLE",
  environment: "SIMULATION",
  read_only: true,
};
const TITLE = "Observation du compte de démo A (D11)";
const REPORT_SHA = "a".repeat(64);
const ISSUE_SHA = "b".repeat(64);

function proven(over: Partial<ObservationResponse["read"] & object> = {}): ObservationResponse {
  return {
    meta: META,
    availability: "AVAILABLE",
    label: "observation historique, pas une connexion active",
    source: { name: "rapport d'observation local (D11)", data_origin: "SIMULATED" },
    report_file: "essai-observation-a.json",
    issue_file: "essai-observation-a.issue.json",
    report_sha256: REPORT_SHA,
    issue_sha256: ISSUE_SHA,
    checksums: "MATCHED",
    proof: "PROVEN",
    refusals: [],
    issue: {
      outcome: "terminé",
      exit_code: 0,
      started_at: "2026-12-19T21:00:12Z",
      ended_at: "2026-12-19T21:00:41Z",
    },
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
      observed_at: "2026-12-19T21:00:41Z",
      age_seconds: 28_759,
      ...over,
    },
    series: null,
  };
}

function withoutRead(over: Partial<ObservationResponse>): ObservationResponse {
  return { ...proven(), issue: null, read: null, ...over };
}

function serve(observation: ObservationResponse | null) {
  const fetcher = vi.fn(async (input: RequestInfo | URL) => {
    const path = String(input).replace("/api/v1/", "");
    if (path !== "observation" || observation === null) throw new TypeError("Failed to fetch");
    return new Response(JSON.stringify(observation), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  });
  vi.stubGlobal("fetch", fetcher);
  return fetcher;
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

describe("/system: D11 observation report", () => {
  it("shows a proven complete read as historical, with its real time, age and both fingerprints", async () => {
    serve(proven());
    const region = await panel();
    const view = within(region);
    expect(await view.findByText("Observation historique, pas une connexion active")).toBeTruthy();
    expect(view.getByText("Lecture complète")).toBeTruthy();
    expect(view.getByText("compte de démo A")).toBeTruthy();
    expect(view.getByText("Observé")).toBeTruthy();
    expect(view.getByText("terminé, code de sortie 0")).toBeTruthy();
    expect(view.getByText("Heure réelle de l'observation (fin)")).toBeTruthy();
    expect(region.querySelector('time[datetime="2026-12-19T21:00:41Z"]')).not.toBeNull();
    expect(view.getByText("7 h")).toBeTruthy();
    expect(view.getByText(REPORT_SHA)).toBeTruthy();
    expect(view.getByText(ISSUE_SHA)).toBeTruthy();
    expect(view.getByText("conformes")).toBeTruthy();
  });

  it("keeps the validated balance read apart from the amount, never shown", async () => {
    serve(proven());
    const view = within(await panel());
    const balance = (await view.findByText("Lecture du solde validée")).closest("div");
    expect(balance?.textContent).toContain("oui");
    const amount = view.getByText("Montant").closest("div");
    expect(amount?.textContent).toContain("non disponible");
  });

  it("names a partial read by the level reached, never complete", async () => {
    serve(proven({ level: "ACCOUNT_CHECKED", complete: false, balance_read: false }));
    const view = within(await panel());
    expect(await view.findByText("Lecture partielle, niveau atteint : compte contrôlé")).toBeTruthy();
    expect(view.queryByText("Lecture complète")).toBeNull();
    expect(view.getByText("Lecture du solde validée").closest("div")?.textContent).toContain("non");
    expect(view.getByText("Montant").closest("div")?.textContent).toContain("non disponible");
  });

  it("without a readable outcome file says « preuve absente » and shows no level", async () => {
    serve(withoutRead({ proof: "ABSENT", issue_sha256: null, checksums: "NOT_PROVIDED" }));
    const region = await panel();
    const view = within(region);
    expect(await view.findByText(/Preuve absente/)).toBeTruthy();
    expect(view.getByText("Observation historique, pas une connexion active")).toBeTruthy();
    expect(view.queryByText(/Niveau atteint/)).toBeNull();
    expect(view.queryByText("Observé")).toBeNull();
    expect(view.queryByText(/Lecture complète|Lecture partielle/)).toBeNull();
    expect(view.getByText(REPORT_SHA)).toBeTruthy();
  });

  it("shows a fingerprint deviation as a refusal, never as observed", async () => {
    serve(withoutRead({ proof: "REFUSED", checksums: "REFUSED", refusals: ["CHECKSUM_MISMATCH"] }));
    const view = within(await panel());
    expect(await view.findByText(/Rapport refusé/)).toBeTruthy();
    expect(view.getByText(/empreinte différente de l'attendue/)).toBeTruthy();
    expect(view.getByText("écart : refus")).toBeTruthy();
    expect(view.queryByText("Observé")).toBeNull();
    expect(view.queryByText(/Niveau atteint/)).toBeNull();
  });

  it("says « non déployé » without any value when no report is configured", async () => {
    serve(
      withoutRead({
        availability: "NOT_DEPLOYED",
        proof: null,
        report_file: null,
        issue_file: null,
        report_sha256: null,
        issue_sha256: null,
        checksums: "NOT_PROVIDED",
        source: { name: "rapport d'observation local (D11)", data_origin: null },
      }),
    );
    const view = within(await panel());
    expect(await view.findByText("Aucun rapport d'observation configuré")).toBeTruthy();
    expect(view.getByText("Observation historique, pas une connexion active")).toBeTruthy();
    expect(view.queryByText(/SHA-256/)).toBeNull();
  });

  it("shows an unreachable API as unreachable, with no value in its place", async () => {
    serve(null);
    const view = within(await panel());
    expect(await view.findByText(/API locale injoignable/, {}, { timeout: 5000 })).toBeTruthy();
    expect(view.queryByText("Lecture complète")).toBeNull();
    expect(view.queryByText(/non disponible/)).toBeNull();
  });

  it("never presents the observation as fresh and has no detectable accessibility violation", async () => {
    serve(proven());
    const region = await panel();
    await within(region).findByText("Lecture complète");
    expect(region.textContent).not.toMatch(/À jour/);
    expect(await axeViolations(document.body)).toEqual([]);
  });
});
