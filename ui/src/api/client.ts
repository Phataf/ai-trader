/**
 * Client of the local read API (milestone 4.2): `GET /api/v1/*` on the same origin. In development Vite relays
 * `/api` to `127.0.0.1:8765`; the API itself only listens on the loopback address.
 *
 * Rules: no credentials, no cache (`no-store`, and the service worker never touches `/api/`), nothing persisted.
 * A failure is reported as such and never replaced by mock data or by zeros. A response is refused when it does
 * not declare itself read-only, has an unknown version, or carries a real-account provenance (`XM_REAL`): the real
 * mode stays locked (ADR 0006) and the interface does not display it.
 */
import type {
  AccountsResponse,
  AccountUnitsResponse,
  EnvironmentResponse,
  ExploratoryResultsResponse,
  IncidentsResponse,
  IntegrityResponse,
  MandatesResponse,
  ObservationResponse,
  RiskResponse,
  ServiceSessionsResponse,
  ServicesResponse,
  SimulationChainResponse,
  SimulationsResponse,
} from "./generated";

export const API_PREFIX = "/api/v1";
const TIMEOUT_MS = 8_000;

export type ApiFailure =
  /** Network error, timeout or API not started. */
  | "unreachable"
  /** The API answered with an error code (its body never carries details). */
  | "http"
  /** The body is not the expected shape, or breaks a rule above. */
  | "refused";

export class ApiError extends Error {
  readonly failure: ApiFailure;
  readonly status: number | null;

  constructor(failure: ApiFailure, status: number | null = null) {
    super(failure === "http" ? `api_${failure}_${status ?? 0}` : `api_${failure}`);
    this.name = "ApiError";
    this.failure = failure;
    this.status = status;
  }
}

interface Envelope {
  meta: { api_version: string; read_only: boolean; generated_at: string };
}

function isEnvelope(body: unknown): body is Envelope {
  if (typeof body !== "object" || body === null || !("meta" in body)) return false;
  const meta = (body as { meta: unknown }).meta;
  if (typeof meta !== "object" || meta === null) return false;
  const m = meta as Record<string, unknown>;
  return m.api_version === "v1" && m.read_only === true && typeof m.generated_at === "string";
}

/** True when any `data_origin` in the body names the real account. */
function mentionsRealOrigin(body: unknown): boolean {
  if (Array.isArray(body)) return body.some(mentionsRealOrigin);
  if (typeof body !== "object" || body === null) return false;
  for (const [key, value] of Object.entries(body)) {
    if ((key === "data_origin" || key === "expected_data_origin") && value === "XM_REAL") return true;
    if (mentionsRealOrigin(value)) return true;
  }
  return false;
}

export async function getJson<T extends Envelope>(path: string, fetcher: typeof fetch = fetch): Promise<T> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), TIMEOUT_MS);
  let response: Response;
  try {
    response = await fetcher(`${API_PREFIX}/${path}`, {
      method: "GET",
      cache: "no-store",
      credentials: "omit",
      headers: { Accept: "application/json" },
      signal: controller.signal,
    });
  } catch {
    throw new ApiError("unreachable");
  } finally {
    clearTimeout(timer);
  }
  if (!response.ok) {
    // The API always answers an error with a fixed JSON code. Anything else (the dev relay's own error page when
    // nothing listens on 127.0.0.1:8765) means the API was not reached.
    const code = await response.json().then(
      (b: unknown) =>
        typeof b === "object" && b !== null && "error" in b ? (b as { error: unknown }).error : null,
      () => null,
    );
    throw new ApiError(typeof code === "string" ? "http" : "unreachable", response.status);
  }
  let body: unknown;
  try {
    body = await response.json();
  } catch {
    throw new ApiError("refused");
  }
  if (!isEnvelope(body) || mentionsRealOrigin(body)) throw new ApiError("refused");
  return body as T;
}

export const api = {
  environment: (f?: typeof fetch) => getJson<EnvironmentResponse>("environment", f),
  services: (f?: typeof fetch) => getJson<ServicesResponse>("services", f),
  integrity: (f?: typeof fetch) => getJson<IntegrityResponse>("integrity", f),
  accounts: (f?: typeof fetch) => getJson<AccountsResponse>("accounts", f),
  mandates: (f?: typeof fetch) => getJson<MandatesResponse>("mandates", f),
  risk: (f?: typeof fetch) => getJson<RiskResponse>("risk", f),
  simulations: (f?: typeof fetch) => getJson<SimulationsResponse>("simulations", f),
  observation: (f?: typeof fetch) => getJson<ObservationResponse>("observation", f),
  simulationChain: (f?: typeof fetch) => getJson<SimulationChainResponse>("simulation-chain", f),
  exploratoryResults: (f?: typeof fetch) => getJson<ExploratoryResultsResponse>("exploratory-results", f),
  incidents: (f?: typeof fetch) => getJson<IncidentsResponse>("incidents", f),
  serviceSessions: (f?: typeof fetch) => getJson<ServiceSessionsResponse>("service-sessions", f),
  accountUnits: (f?: typeof fetch) => getJson<AccountUnitsResponse>("account-units", f),
};
