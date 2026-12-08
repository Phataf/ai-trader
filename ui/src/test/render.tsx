import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { render } from "@testing-library/react";
import type { ReactNode } from "react";
import { PreferencesProvider } from "@/app/preferences";
import { makeRouter } from "@/app/router";
import { DataProvider } from "@/data/hooks";
import { mockDataSource } from "@/data/mockSource";
import type { DataSource } from "@/data/source";
import { I18nProvider } from "@/i18n";

export function Providers({
  children,
  source = mockDataSource,
}: {
  children: ReactNode;
  source?: DataSource;
}) {
  return (
    <I18nProvider locale="fr-FR">
      <PreferencesProvider>
        <DataProvider source={source}>{children}</DataProvider>
      </PreferencesProvider>
    </I18nProvider>
  );
}

/** Mounts the whole application (shell, router, data source: mock by default) at the given URL. */
export function renderApp(url: string, source: DataSource = mockDataSource) {
  const router = makeRouter(createMemoryHistory({ initialEntries: [url] }));
  const utils = render(
    <Providers source={source}>
      <RouterProvider router={router} />
    </Providers>,
  );
  return { router, ...utils };
}
