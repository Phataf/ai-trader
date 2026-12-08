/**
 * Data mode, fixed at build time (`VITE_DATA_MODE`): `mock` (default) shows the marked mock-ups of milestone 4.1;
 * `operational` reads the local API only. The two never mix: operational mode has no fallback to mock data, and a
 * view without an operational source says so instead of showing fixtures.
 */
export type DataMode = "mock" | "operational";

export const DATA_MODE: DataMode = import.meta.env.VITE_DATA_MODE === "operational" ? "operational" : "mock";
