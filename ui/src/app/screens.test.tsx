import { screen, waitFor } from "@testing-library/react";
import { axeViolations } from "@/test/axe";
import { renderApp } from "@/test/render";

/** Every route of the shell, with the title its page must show. */
const ROUTES: [string, RegExp][] = [
  ["/", /Vue d'ensemble/],
  ["/traders", /Comparaison des traders/],
  ["/trading", /Positions, ordres et performances/],
  ["/trading?tab=orders", /Positions, ordres et performances/],
  ["/trading?tab=performance", /Positions, ordres et performances/],
  ["/decisions", /Décisions/],
  ["/decisions?id=d-1042", /Décisions/],
  ["/conversation", /Conversation avec le trader IA/],
  ["/lab", /AI Research Lab/],
  ["/lab?tab=strategies", /AI Research Lab/],
  ["/lab?tab=knowledge", /AI Research Lab/],
  ["/lab?tab=exposures", /AI Research Lab/],
  ["/intelligence", /Intelligence financière/],
  ["/models", /Modèles et fournisseurs/],
  ["/costs", /Coûts et abonnements/],
  ["/risk", /Risques et incidents/],
  ["/mandates", /Mandats et autorisations/],
  ["/audit", /Journal d'audit/],
  ["/system", /Services et intégrité/],
  ["/settings", /Préférences/],
  ["/design-system", /Design system/],
];

/** Labels of operational actions that must never be live in the read-only interface of milestone 4.1. */
const OPERATIONAL =
  /signer|envoyer|déclencher|acheter|vendre|clôturer|passer un ordre|retirer|déposer|nouveau fil/i;

async function settle() {
  await waitFor(() => expect(document.querySelectorAll("[data-skeleton]")).toHaveLength(0), {
    timeout: 5000,
  });
  await waitFor(() => expect(screen.queryAllByText(/Lecture impossible/)).toHaveLength(0));
}

describe.each(ROUTES)("route %s", (url, title) => {
  it("renders its page inside the shell, marked as fictitious data", async () => {
    renderApp(url);
    expect(await screen.findByRole("heading", { level: 1, name: title }, { timeout: 5000 })).toBeTruthy();
    await settle();
    // Permanent environment and mock-up markers (owner decision, 2026-12-07).
    expect(screen.getAllByText(/Simulation/).length).toBeGreaterThan(0);
    expect(screen.getByText(/Maquette — données fictives/)).toBeTruthy();
  });

  it("offers no live operational action", async () => {
    renderApp(url);
    await screen.findByRole("heading", { level: 1, name: title }, { timeout: 5000 });
    await settle();
    const live = screen
      .queryAllByRole("button")
      .filter((b) => OPERATIONAL.test(b.getAttribute("aria-label") ?? b.textContent ?? ""))
      .filter((b) => !(b as HTMLButtonElement).disabled && b.getAttribute("aria-disabled") !== "true");
    expect(live.map((b) => b.textContent)).toEqual([]);
  });

  it("has no detectable accessibility violation", async () => {
    const { container } = renderApp(url);
    await screen.findByRole("heading", { level: 1, name: title }, { timeout: 5000 });
    await settle();
    expect(await axeViolations(container)).toEqual([]);
  }, 20_000);
});

describe("Mock-up honesty (owner review, 2026-12-08)", () => {
  it("shows the quarantined news of decision d-1042 as excluded, with its reason", async () => {
    renderApp("/decisions?id=d-1042");
    const excluded = await screen.findAllByText("Exclue de la décision", undefined, { timeout: 5000 });
    expect(excluded.length).toBeGreaterThan(0);
    expect(screen.getAllByText(/En quarantaine à l'instant de la décision/).length).toBeGreaterThan(0);
  });

  it("labels the A/B/C comparison as not comparable when a condition gap is declared", async () => {
    renderApp("/traders");
    expect(
      await screen.findByText("Non comparable : écart déclaré", undefined, { timeout: 5000 }),
    ).toBeTruthy();
    expect(screen.queryByText("Comparaison contrôlée", { selector: "span[data-tone]" })).toBeNull();
    expect(screen.getByText("Ultra Low Standard")).toBeTruthy();
  });

  it("states that a positive Lab conclusion is not a qualification", async () => {
    renderApp("/lab");
    expect(
      await screen.findByText(/elle ne qualifie pas la stratégie/, undefined, { timeout: 5000 }),
    ).toBeTruthy();
  });
});
