import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { render } from "@testing-library/react";
import type { ReactNode } from "react";
import { PreferencesProvider } from "@/app/preferences";
import { makeRouter } from "@/app/router";
import { DataProvider } from "@/data/hooks";
import { mockDataSource } from "@/data/mockSource";
import { I18nProvider } from "@/i18n";

export function Providers({ children }: { children: ReactNode }) {
  return (
    <I18nProvider locale="fr-FR">
      <PreferencesProvider>
        <DataProvider source={mockDataSource}>{children}</DataProvider>
      </PreferencesProvider>
    </I18nProvider>
  );
}

/** Mounts the whole application (shell, router, mock data source) at the given URL. */
export function renderApp(url: string) {
  const router = makeRouter(createMemoryHistory({ initialEntries: [url] }));
  const utils = render(
    <Providers>
      <RouterProvider router={router} />
    </Providers>,
  );
  return { router, ...utils };
}
