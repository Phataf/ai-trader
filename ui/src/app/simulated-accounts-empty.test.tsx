/**
 * The overview lists the demo accounts only. Over a simulation database, an empty list must not claim that no account
 * was photographed: the simulated accounts are simply not shown yet.
 */
import { screen } from "@testing-library/react";
import type { AccountsResponse, ResponseMeta } from "@/api/generated";
import { operationalDataSource } from "@/data/operationalSource";
import { renderApp } from "@/test/render";

function meta(kind: "SIMULATION" | "OPERATIONAL"): ResponseMeta {
  return {
    api_version: "v1",
    generated_at: "2026-12-08T06:00:00Z",
    database: "AVAILABLE",
    environment: kind,
    read_only: true,
  };
}

function serve(kind: "SIMULATION" | "OPERATIONAL") {
  const accounts: AccountsResponse = {
    meta: meta(kind),
    declared_availability: "NOT_DEPLOYED",
    stale_after_seconds: 120,
    accounts: [],
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      if (!String(input).endsWith("/accounts")) throw new TypeError("Failed to fetch");
      return new Response(JSON.stringify(accounts), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }),
  );
}

const NOT_SHOWN = "Les comptes simulés ne sont pas encore affichés.";
const NONE = "Aucun compte déclaré ni photographié.";

describe("empty account list", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("says over a simulation database that simulated accounts are not shown yet", async () => {
    serve("SIMULATION");
    renderApp("/", operationalDataSource);
    expect((await screen.findAllByText(NOT_SHOWN, {}, { timeout: 5000 })).length).toBeGreaterThan(0);
    expect(screen.queryByText(NONE)).toBeNull();
  });

  it("keeps saying over an operational database that no account is known", async () => {
    serve("OPERATIONAL");
    renderApp("/", operationalDataSource);
    expect((await screen.findAllByText(NONE, {}, { timeout: 5000 })).length).toBeGreaterThan(0);
    expect(screen.queryByText(NOT_SHOWN)).toBeNull();
  });
});
