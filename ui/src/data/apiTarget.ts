/**
 * Which local read API the interface relays to (`vite.config.ts`): the owner's on 8765, by default, or the simulation
 * one on 8766, only when `TRADERIA_UI_API_PORT` asks for it. Any other value refuses to start: never a silent default.
 */
export type ApiKind = "owner" | "simulation";

export type ApiTarget = { kind: ApiKind; port: 8765 | 8766 };

export function apiTarget(value: string | undefined): ApiTarget {
  if (value === undefined || value === "8765") return { kind: "owner", port: 8765 };
  if (value === "8766") return { kind: "simulation", port: 8766 };
  throw new Error(`TRADERIA_UI_API_PORT refusé (${JSON.stringify(value)}) : 8765 ou 8766 seulement.`);
}

/**
 * An operational build carries the name of the API it was made for (`api-target.txt`): serving it through a relay to
 * the other API would name one and read the other. A build without the mark predates it: it is an owner build.
 */
export function assertBuiltFor(mark: string | undefined, target: ApiTarget): void {
  const built: ApiKind = mark === "simulation" ? "simulation" : "owner";
  if (built === target.kind) return;
  const name = built === "simulation" ? "de simulation" : "du propriétaire";
  throw new Error(
    `Build construit pour l'API ${name} : reconstruire, ou régler TRADERIA_UI_API_PORT en conséquence.`,
  );
}
