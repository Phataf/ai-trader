import { useApiEnvironment } from "@/api/hooks";
import { useDataSource } from "@/data/hooks";
import type { Environment } from "@/domain/types";

/**
 * Environment shown on screen. Mock mode: the fixtures' declared environment. Operational mode: the type of the
 * database as declared by the API (an operational base expects XM demo data), « inconnu » until then or on failure:
 * never guessed from fixtures, never deduced from the port the interface relays to.
 */
export function useEnvironment(): Environment {
  const { info } = useDataSource();
  const query = useApiEnvironment(!info.mock);
  if (info.mock) return info.environment;
  if (query.isError || !query.data) return "UNKNOWN";
  const env = query.data.environment;
  if (env.availability !== "AVAILABLE") return "UNKNOWN";
  if (env.expected_data_origin === "XM_DEMO") return "DEMO";
  if (env.expected_data_origin === "SIMULATED") return "SIMULATION";
  return "UNKNOWN";
}
