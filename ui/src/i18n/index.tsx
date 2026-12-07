import { createContext, type ReactNode, useContext } from "react";
import { fr, type Messages } from "./fr";

interface I18n {
  locale: string;
  m: Messages;
}

const catalogues: Record<string, Messages> = { "fr-FR": fr };

const I18nContext = createContext<I18n>({ locale: "fr-FR", m: fr });

export function I18nProvider({ locale = "fr-FR", children }: { locale?: string; children: ReactNode }) {
  const m = catalogues[locale] ?? fr;
  return <I18nContext.Provider value={{ locale, m }}>{children}</I18nContext.Provider>;
}

export function useI18n(): I18n {
  return useContext(I18nContext);
}
