import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { render } from "@testing-library/react";
import type { ReactNode } from "react";
import { PreferencesProvider } from "@/app/preferences";
import { makeRouter } from "@/app/router";
import { DataProvider } from "@/data/hooks";
import { mockDataSource } from "@/data/mockSource";
import type { DataSource } from "@/data/source";
import { I18nProvider } from "@/i18n";
import { type ClockQualification, ClockQualificationProvider } from "@/lib/clock";

export function Providers({
  children,
  source = mockDataSource,
  clock = "UNQUALIFIED",
}: {
  children: ReactNode;
  source?: DataSource;
  /** Qualification des horloges (D3) ; « non qualifiée » comme dans l'application. */
  clock?: ClockQualification;
}) {
  return (
    <I18nProvider locale="fr-FR">
      <PreferencesProvider>
        <ClockQualificationProvider value={clock}>
          <DataProvider source={source}>{children}</DataProvider>
        </ClockQualificationProvider>
      </PreferencesProvider>
    </I18nProvider>
  );
}

/** Mounts the whole application (shell, router, data source: mock by default) at the given URL. */
export function renderApp(url: string, source: DataSource = mockDataSource, clock?: ClockQualification) {
  const router = makeRouter(createMemoryHistory({ initialEntries: [url] }));
  const utils = render(
    <Providers source={source} clock={clock}>
      <RouterProvider router={router} />
    </Providers>,
  );
  return { router, ...utils };
}
