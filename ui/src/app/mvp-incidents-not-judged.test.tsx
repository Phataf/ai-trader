/**
 * Une intention que le service n'a pas pu juger ne laisse ni décision ni refus à l'audit : elle n'est ni dans la liste
 * des refus ni dans leur compte. L'écran le dit, pour qu'une liste vide ne se lise pas « rien n'a été écarté ».
 */
import { screen } from "@testing-library/react";
import type { IncidentsResponse, ResponseMeta } from "@/api/generated";
import { operationalDataSource } from "@/data/operationalSource";
import { renderApp } from "@/test/render";

const NOTE = "Une intention que le service n'a pas pu juger n'est ni listée ni comptée ici";

const META: ResponseMeta = {
  api_version: "v1",
  generated_at: "2026-12-08T07:00:00Z",
  database: "AVAILABLE",
  environment: "SIMULATION",
  read_only: true,
};

function incidents(unrecorded: number | null): IncidentsResponse {
  return {
    meta: META,
    blocks_availability: "NOT_DEPLOYED",
    blocks: [],
    refusals_availability: "AVAILABLE",
    refusals: [],
    unrecorded_refusals: unrecorded,
    lost_intents: 0,
    audit_availability: "NOT_DEPLOYED",
    audit: [],
  };
}

const fetchMock = vi.fn();

async function refusalsSection(body: IncidentsResponse): Promise<HTMLElement> {
  fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
    if (String(input).replace("/api/v1/", "") !== "incidents") throw new TypeError("Failed to fetch");
    return new Response(JSON.stringify(body), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  });
  vi.stubGlobal("fetch", fetchMock);
  renderApp("/incidents", operationalDataSource);
  await screen.findByRole("heading", { name: "Refus" }, { timeout: 5000 });
  const found = document.querySelector<HTMLElement>("section[aria-labelledby='incidents-refusals-title']");
  if (!found) throw new Error("refusals section not shown");
  return found;
}

afterEach(() => {
  fetchMock.mockReset();
  vi.unstubAllGlobals();
});

describe("/incidents: an intent that was never judged is not passed off as no refusal", () => {
  it.each([0, 2, null])("says what the refusals leave out (count: %s)", async (unrecorded) => {
    const refusals = await refusalsSection(incidents(unrecorded));
    expect(refusals.textContent).toContain(NOTE);
    expect(refusals.textContent).toContain("Chaîne simulée");
  });
});
