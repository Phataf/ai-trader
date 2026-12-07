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
