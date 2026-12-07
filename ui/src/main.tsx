import "./styles/base.css";
import { RouterProvider } from "@tanstack/react-router";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { PreferencesProvider } from "./app/preferences";
import { router } from "./app/router";
import { DataProvider } from "./data/hooks";
import { mockDataSource } from "./data/mockSource";
import { I18nProvider } from "./i18n";

const root = document.getElementById("root");
if (!root) throw new Error("Missing #root element");

createRoot(root).render(
  <StrictMode>
    <I18nProvider locale="fr-FR">
      <PreferencesProvider>
        <DataProvider source={mockDataSource}>
          <RouterProvider router={router} />
        </DataProvider>
      </PreferencesProvider>
    </I18nProvider>
  </StrictMode>,
);

// Static shell only: the service worker never caches data (public/sw.js).
if (import.meta.env.PROD && "serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("/sw.js").catch((error: unknown) => {
      console.error("Service worker registration failed", error);
    });
  });
}
