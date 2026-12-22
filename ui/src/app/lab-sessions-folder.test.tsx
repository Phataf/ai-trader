/**
 * /lab, simulated sessions: « nothing » has three causes and three sentences. No folder to read (not configured, or
 * absent), a folder read and empty, and a folder that cannot be read. Only the second one says there is no session.
 */
import { screen, within } from "@testing-library/react";
import type { Availability, SimulationsResponse } from "@/api/generated";
import { operationalDataSource } from "@/data/operationalSource";
import { renderApp } from "@/test/render";

const NO_FOLDER = "Aucun dossier de séances : non configuré ou absent.";
const NO_SESSION = "Aucune séance simulée.";
const FOLDER_READ = "Dossier configuré et lu.";
const UNREADABLE = "Dossier des séances illisible : lecture impossible.";

function serve(availability: Availability) {
  const body: SimulationsResponse = {
    meta: {
      api_version: "v1",
      generated_at: "2026-12-18T09:00:00Z",
      database: "AVAILABLE",
      environment: "SIMULATION",
      read_only: true,
    },
    availability,
    source: { name: "var/simulated-sessions", data_origin: "SIMULATED" },
    max_files: 50,
    max_file_bytes: 262144,
    sessions: [],
    refused: [],
    unread_files: 0,
    ignored_entries: 0,
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      if (!String(input).endsWith("/simulations")) throw new TypeError("Failed to fetch");
      return new Response(JSON.stringify(body), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }),
  );
}

async function panelSaying(sentence: string) {
  renderApp("/lab", operationalDataSource);
  const panel = await screen.findByRole("region", { name: "Séances simulées" }, { timeout: 5000 });
  expect(await within(panel).findByText(sentence, {}, { timeout: 5000 })).toBeTruthy();
  return within(panel);
}

describe("/lab with no session to show", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("says there is no folder, without claiming there is no session", async () => {
    serve("NOT_DEPLOYED");
    const panel = await panelSaying(NO_FOLDER);
    expect(panel.queryByText(NO_SESSION)).toBeNull();
    expect(panel.queryByText(FOLDER_READ)).toBeNull();
    expect(panel.queryByText(UNREADABLE)).toBeNull();
  });

  it("says the configured folder was read and holds no session", async () => {
    serve("AVAILABLE");
    const panel = await panelSaying(NO_SESSION);
    expect(panel.getByText(FOLDER_READ)).toBeTruthy();
    expect(panel.queryByText(NO_FOLDER)).toBeNull();
    expect(panel.queryByText(UNREADABLE)).toBeNull();
  });

  it("says the folder cannot be read, and claims nothing about its sessions", async () => {
    serve("UNAVAILABLE");
    const panel = await panelSaying(UNREADABLE);
    expect(panel.queryByText(NO_SESSION)).toBeNull();
    expect(panel.queryByText(NO_FOLDER)).toBeNull();
  });
});
