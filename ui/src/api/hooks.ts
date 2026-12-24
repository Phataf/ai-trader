import { useQuery } from "@tanstack/react-query";
import { api } from "./client";

/**
 * Polling of the read API. Kept in memory only (TanStack Query, no persister): closing the tab forgets everything.
 * Each read shows its own instant; a failed read shows no earlier value (see `HealthOverview`).
 * `enabled: false` in mock mode: the mock-ups never call the API.
 */
const POLL_MS = 15_000;
const options = { refetchInterval: POLL_MS, staleTime: 10_000, gcTime: 60_000, retry: 1 } as const;

export const useApiEnvironment = (enabled = true) =>
  useQuery({ queryKey: ["api", "environment"], queryFn: () => api.environment(), enabled, ...options });
export const useApiServices = () =>
  useQuery({ queryKey: ["api", "services"], queryFn: () => api.services(), ...options });
export const useApiIntegrity = () =>
  useQuery({ queryKey: ["api", "integrity"], queryFn: () => api.integrity(), ...options });
export const useApiAccounts = () =>
  useQuery({ queryKey: ["api", "accounts"], queryFn: () => api.accounts(), ...options });
export const useApiMandates = () =>
  useQuery({ queryKey: ["api", "mandates"], queryFn: () => api.mandates(), ...options });
export const useApiRisk = () =>
  useQuery({ queryKey: ["api", "risk"], queryFn: () => api.risk(), ...options });
export const useApiSimulations = () =>
  useQuery({ queryKey: ["api", "simulations"], queryFn: () => api.simulations(), ...options });
export const useApiObservation = () =>
  useQuery({ queryKey: ["api", "observation"], queryFn: () => api.observation(), ...options });
export const useApiSimulationChain = () =>
  useQuery({ queryKey: ["api", "simulation-chain"], queryFn: () => api.simulationChain(), ...options });
export const useApiExploratoryResults = () =>
  useQuery({ queryKey: ["api", "exploratory-results"], queryFn: () => api.exploratoryResults(), ...options });
export const useApiIncidents = () =>
  useQuery({ queryKey: ["api", "incidents"], queryFn: () => api.incidents(), ...options });
export const useApiServiceSessions = () =>
  useQuery({ queryKey: ["api", "service-sessions"], queryFn: () => api.serviceSessions(), ...options });
export const useApiAccountUnits = () =>
  useQuery({ queryKey: ["api", "account-units"], queryFn: () => api.accountUnits(), ...options });
