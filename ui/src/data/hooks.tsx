import { QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";
import { createContext, type ReactNode, useContext, useState } from "react";
import type { Sourced, TraderId } from "@/domain/types";
import type { DataSource } from "./source";

const DataSourceContext = createContext<DataSource | null>(null);

export function DataProvider({ source, children }: { source: DataSource; children: ReactNode }) {
  const [client] = useState(
    () =>
      new QueryClient({
        defaultOptions: {
          // Mock data never change; the API of 4.2 will set its own freshness per resource.
          queries: { staleTime: Number.POSITIVE_INFINITY, retry: false, refetchOnWindowFocus: false },
        },
      }),
  );
  return (
    <DataSourceContext.Provider value={source}>
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    </DataSourceContext.Provider>
  );
}

export function useDataSource(): DataSource {
  const source = useContext(DataSourceContext);
  if (!source) throw new Error("useDataSource outside DataProvider");
  return source;
}

type Loader<T> = (source: DataSource) => Promise<Sourced<T>>;

function useSourced<T>(key: readonly unknown[], load: Loader<T>) {
  const source = useDataSource();
  return useQuery({ queryKey: key, queryFn: () => load(source) });
}

export const useOverview = () => useSourced(["overview"], (s) => s.overview());
export const useTraders = () => useSourced(["traders"], (s) => s.traders());
export const useCampaign = () => useSourced(["campaign"], (s) => s.campaign());
export const usePositions = () => useSourced(["positions"], (s) => s.positions());
export const useDeals = () => useSourced(["deals"], (s) => s.deals());
export const useLedger = (trader: TraderId) => useSourced(["ledger", trader], (s) => s.ledger(trader));
export const useCandles = (symbol: string) => useSourced(["candles", symbol], (s) => s.candles(symbol));
export const useDecisions = () => useSourced(["decisions"], (s) => s.decisions());
export const useDecision = (id: string | undefined) =>
  useSourced(["decision", id ?? ""], (s) =>
    id ? s.decision(id) : Promise.resolve({ data: null, data_origin: "SIMULATED", as_of: "", mock: true }),
  );
export const useThreads = () => useSourced(["threads"], (s) => s.threads());
export const useExperiments = () => useSourced(["experiments"], (s) => s.experiments());
export const useStrategies = () => useSourced(["strategies"], (s) => s.strategies());
export const useKnowledge = () => useSourced(["knowledge"], (s) => s.knowledge());
export const useExposures = () => useSourced(["exposures"], (s) => s.exposures());
export const useNews = () => useSourced(["news"], (s) => s.news());
export const useSources = () => useSourced(["sources"], (s) => s.sources());
export const useCalendar = () => useSourced(["calendar"], (s) => s.calendar());
export const useRegimes = () => useSourced(["regimes"], (s) => s.regimes());
export const useModels = () => useSourced(["models"], (s) => s.models());
export const useCosts = () => useSourced(["costs"], (s) => s.costs());
export const useRisk = () => useSourced(["risk"], (s) => s.risk());
export const useMandates = () => useSourced(["mandates"], (s) => s.mandates());
export const useAudit = () => useSourced(["audit"], (s) => s.audit());
export const useServices = () => useSourced(["services"], (s) => s.services());
