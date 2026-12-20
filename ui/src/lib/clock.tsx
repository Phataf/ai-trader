/**
 * Qualification des horloges (D3). Tant que D3 n'a pas qualifié les horloges de l'hôte, de la base et du serveur du
 * courtier, un âge ou une fraîcheur calculés par l'API comparent des horloges non vérifiées : l'interface ne présente
 * alors aucune donnée comme fraîche et affiche le bandeau « horloge non qualifiée » (décision du propriétaire du
 * 2026-12-17, 21:42).
 *
 * La valeur par défaut est « non qualifiée » et rien dans l'application ne la change : aucune réponse de l'API ne
 * porte aujourd'hui la qualification. La lever demandera, après D3, une source explicite (un champ de l'API), jamais
 * une supposition. Les tests passent une autre valeur pour prouver le comportement une fois l'horloge qualifiée.
 */
import { createContext, type ReactNode, useContext } from "react";

export type ClockQualification = "UNQUALIFIED" | "QUALIFIED";

const ClockQualificationContext = createContext<ClockQualification>("UNQUALIFIED");

export function ClockQualificationProvider({
  value,
  children,
}: {
  value: ClockQualification;
  children: ReactNode;
}) {
  return <ClockQualificationContext.Provider value={value}>{children}</ClockQualificationContext.Provider>;
}

/** Vrai seulement si l'horloge a été explicitement qualifiée ; toute autre situation vaut « non qualifiée ». */
export function useClockQualified(): boolean {
  return useContext(ClockQualificationContext) === "QUALIFIED";
}
