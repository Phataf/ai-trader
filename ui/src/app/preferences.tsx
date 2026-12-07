import { createContext, type ReactNode, useCallback, useContext, useEffect, useMemo, useState } from "react";

export type ThemePref = "system" | "dark" | "light";
export type Density = "comfortable" | "compact";
export type PnlPalette = "classic" | "accessible";

export interface Preferences {
  theme: ThemePref;
  density: Density;
  pnl: PnlPalette;
  sidebarCollapsed: boolean;
}

const DEFAULTS: Preferences = {
  theme: "system",
  density: "comfortable",
  pnl: "classic",
  sidebarCollapsed: false,
};
/** Interface preferences only: no financial data, no identifier, no secret is ever stored in the browser. */
const STORAGE_KEY = "traderia.ui.preferences.v1";

function load(): Preferences {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) return DEFAULTS;
    const parsed = JSON.parse(raw) as Partial<Preferences>;
    return {
      theme: parsed.theme === "dark" || parsed.theme === "light" ? parsed.theme : "system",
      density: parsed.density === "compact" ? "compact" : "comfortable",
      pnl: parsed.pnl === "accessible" ? "accessible" : "classic",
      sidebarCollapsed: parsed.sidebarCollapsed === true,
    };
  } catch {
    return DEFAULTS;
  }
}

interface PreferencesApi extends Preferences {
  resolvedTheme: "dark" | "light";
  set: <K extends keyof Preferences>(key: K, value: Preferences[K]) => void;
}

const PreferencesContext = createContext<PreferencesApi | null>(null);

function systemTheme(): "dark" | "light" {
  return window.matchMedia?.("(prefers-color-scheme: light)").matches ? "light" : "dark";
}

export function PreferencesProvider({ children }: { children: ReactNode }) {
  const [prefs, setPrefs] = useState<Preferences>(load);
  const [system, setSystem] = useState<"dark" | "light">(systemTheme);

  useEffect(() => {
    const query = window.matchMedia?.("(prefers-color-scheme: light)");
    if (!query) return;
    const onChange = () => setSystem(query.matches ? "light" : "dark");
    query.addEventListener("change", onChange);
    return () => query.removeEventListener("change", onChange);
  }, []);

  const resolvedTheme = prefs.theme === "system" ? system : prefs.theme;

  useEffect(() => {
    const root = document.documentElement;
    root.dataset.theme = resolvedTheme;
    root.dataset.density = prefs.density;
    root.dataset.pnl = prefs.pnl;
    const meta = document.querySelector('meta[name="theme-color"]');
    meta?.setAttribute("content", resolvedTheme === "dark" ? "#121418" : "#f3f2ee");
  }, [resolvedTheme, prefs.density, prefs.pnl]);

  const set = useCallback(<K extends keyof Preferences>(key: K, value: Preferences[K]) => {
    setPrefs((current) => {
      const next = { ...current, [key]: value };
      try {
        window.localStorage.setItem(STORAGE_KEY, JSON.stringify(next));
      } catch {
        // Private browsing or full storage: the preference applies to this session only.
      }
      return next;
    });
  }, []);

  const api = useMemo(() => ({ ...prefs, resolvedTheme, set }), [prefs, resolvedTheme, set]);
  return <PreferencesContext.Provider value={api}>{children}</PreferencesContext.Provider>;
}

export function usePreferences(): PreferencesApi {
  const api = useContext(PreferencesContext);
  if (!api) throw new Error("usePreferences outside PreferencesProvider");
  return api;
}
