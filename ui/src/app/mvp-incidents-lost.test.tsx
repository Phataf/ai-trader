/**
 * Une intention perdue (échue sans issue prouvée) est comptée avec les refus non enregistrés, sans être présentée comme
 * un refus. Quand rien ne l'inscrit, l'écran dit que le comptage est indisponible, jamais qu'il n'y en a aucune.
 */
import { screen } from "@testing-library/react";
import type { IncidentsResponse, ResponseMeta } from "@/api/generated";
import { operationalDataSource } from "@/data/operationalSource";
import { renderApp } from "@/test/render";

const UNAVAILABLE = "Intentions perdues : comptage indisponible";
const REFUSED = "refusés à l'émission selon le journal d'audit";

const META: ResponseMeta = {
  api_version: "v1",
  generated_at: "2026-12-08T07:00:00Z",
  database: "AVAILABLE",
  environment: "SIMULATION",
  read_only: true,
};

function incidents(unrecorded: number | null, lost: number | null): IncidentsResponse {
  return {
    meta: META,
    blocks_availability: "NOT_DEPLOYED",
    blocks: [],
    refusals_availability: "AVAILABLE",
    refusals: [],
    unrecorded_refusals: unrecorded,
    lost_intents: lost,
    audit_availability: "NOT_DEPLOYED",
    audit: [],
  };
}

const fetchMock = vi.fn();

async function refusalsText(body: IncidentsResponse): Promise<string> {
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
  return found.textContent ?? "";
}

afterEach(() => {
  fetchMock.mockReset();
  vi.unstubAllGlobals();
});

describe("/incidents: lost intents are counted, and an uncounted loss is not zero", () => {
  it("says the count of losses is unavailable when nothing records them", async () => {
    const text = await refusalsText(incidents(0, null));
    expect(text).toContain(UNAVAILABLE);
  });

  it("keeps the refusal sentence and says the losses are uncounted", async () => {
    const text = await refusalsText(incidents(2, null));
    expect(text).toContain(`2 ordres ${REFUSED}`);
    expect(text).toContain(UNAVAILABLE);
  });

  it("adds nothing when losses are recorded and none is found", async () => {
    const text = await refusalsText(incidents(0, 0));
    expect(text).not.toContain("perdue");
    expect(text).toContain("Aucune ligne lue.");
  });

  it("does not call a lost intent a refused order", async () => {
    const text = await refusalsText(incidents(3, 1));
    expect(text).toContain("3 refus non enregistrés selon le journal d'audit.");
    expect(text).toContain("Dont 1 intention perdue");
    expect(text).not.toContain(REFUSED);
    expect(text).not.toContain("Aucune ligne lue.");
  });

  it("says nothing about losses apart from the unknown count when the journal is not read", async () => {
    const text = await refusalsText(incidents(null, null));
    expect(text).toContain("leur nombre est inconnu");
    expect(text).not.toContain(UNAVAILABLE);
  });
});
