import type {
  AlertHistoryResponse,
  CreateTripPayload,
  HealthResponse,
  PlanJourneysPayload,
  PlanJourneysResponse,
  RiskApiRequest,
  RiskApiResponse,
  SimulateResponse,
  SimulatorMode,
  StationSearchItem,
  TripResponse,
} from "./types";

const DEFAULT_API_BASE_URL = "http://127.0.0.1:8000";
const DEFAULT_RISK_API_BASE_URL = "https://81h8j3f795.execute-api.ap-southeast-2.amazonaws.com";
const DEFAULT_TIMEOUT_MS = 12000;

export function getApiBaseUrl(): string {
  const configured = import.meta.env.VITE_API_BASE_URL as string | undefined;
  return (configured && configured.trim() ? configured.trim() : DEFAULT_API_BASE_URL).replace(/\/+$/, "");
}

export function getAlertsApiBaseUrl(): string {
  const configured = import.meta.env.VITE_ALERTS_API_BASE_URL as string | undefined;
  return (configured && configured.trim() ? configured.trim() : getApiBaseUrl()).replace(/\/+$/, "");
}

export function getRiskApiBaseUrl(): string {
  const configured = import.meta.env.VITE_RISK_API_BASE_URL as string | undefined;
  return (
    configured && configured.trim() ? configured.trim() : DEFAULT_RISK_API_BASE_URL
  ).replace(/\/+$/, "");
}

export class ApiError extends Error {
  status: number;
  code: string;

  constructor(status: number, code: string, message: string) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

async function requestJsonWithBase<T>(
  baseUrl: string,
  path: string,
  init?: RequestInit,
  timeoutMs = DEFAULT_TIMEOUT_MS,
): Promise<T> {
  const url = `${baseUrl}${path}`;
  const controller = new AbortController();
  let timedOut = false;
  const externalSignal = init?.signal;

  const onExternalAbort = () => controller.abort();
  if (externalSignal) {
    if (externalSignal.aborted) {
      controller.abort();
    } else {
      externalSignal.addEventListener("abort", onExternalAbort, { once: true });
    }
  }

  const timerId = globalThis.setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, timeoutMs);

  let response: Response;
  try {
    response = await fetch(url, {
      ...init,
      signal: controller.signal,
      headers: {
        "Content-Type": "application/json",
        ...(init?.headers ?? {}),
      },
    });
  } catch (err: unknown) {
    if (timedOut) {
      throw new ApiError(408, "TIMEOUT", "Request timed out while contacting the server.");
    }
    if (externalSignal?.aborted || (err instanceof Error && err.name === "AbortError")) {
      throw err;
    }
    const msg =
      err instanceof Error && err.message && !err.message.toLowerCase().includes("fetch")
        ? err.message
        : "Network connection unavailable. Check your connection and try again.";
    throw new ApiError(0, "NETWORK_ERROR", msg);
  } finally {
    globalThis.clearTimeout(timerId);
    if (externalSignal) {
      externalSignal.removeEventListener("abort", onExternalAbort);
    }
  }

  const text = await response.text();
  let parsed: Record<string, unknown> = {};
  if (text) {
    try {
      parsed = JSON.parse(text) as Record<string, unknown>;
    } catch {
      parsed = { message: text };
    }
  }

  if (!response.ok) {
    const code = typeof parsed.error === "string" ? parsed.error : `HTTP_${response.status}`;
    const message =
      typeof parsed.message === "string"
        ? parsed.message
        : `Request failed with status ${response.status}`;
    throw new ApiError(response.status, code, message);
  }

  return parsed as unknown as T;
}

function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  return requestJsonWithBase<T>(getApiBaseUrl(), path, init);
}

export function fetchHealth(): Promise<HealthResponse> {
  return requestJson<HealthResponse>("/api/health");
}

export function searchStations(query: string, limit = 10): Promise<{ stations: StationSearchItem[] }> {
  const qs = new URLSearchParams({ q: query, limit: String(limit) });
  return requestJson<{ stations: StationSearchItem[] }>(`/api/stations?${qs.toString()}`);
}

export function createTrip(payload: CreateTripPayload): Promise<TripResponse> {
  return requestJson<TripResponse>("/api/trips", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function fetchTrip(tripId: string): Promise<TripResponse> {
  return requestJson<TripResponse>(`/api/trips/${encodeURIComponent(tripId)}`);
}

export function simulateTrip(
  tripId: string,
  payload: {
    mode: SimulatorMode;
    injected_delay_min?: number;
    drift_min?: number;
    advance_station?: boolean;
    now?: string;
  },
): Promise<SimulateResponse> {
  return requestJson<SimulateResponse>(`/api/trips/${encodeURIComponent(tripId)}/simulate`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function fetchTripAlerts(tripId: string): Promise<AlertHistoryResponse> {
  return requestJsonWithBase<AlertHistoryResponse>(
    getAlertsApiBaseUrl(),
    `/api/trips/${encodeURIComponent(tripId)}/alerts`,
  );
}

export function planJourneys(payload: PlanJourneysPayload): Promise<PlanJourneysResponse> {
  return requestJson<PlanJourneysResponse>("/api/journeys/plan", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function evaluateWhatIfRisk(
  payload: RiskApiRequest,
  options?: { signal?: AbortSignal; timeoutMs?: number },
): Promise<RiskApiResponse> {
  return requestJsonWithBase<RiskApiResponse>(
    getRiskApiBaseUrl(),
    "/api/risk",
    {
      method: "POST",
      body: JSON.stringify(payload),
      signal: options?.signal,
    },
    options?.timeoutMs ?? DEFAULT_TIMEOUT_MS,
  );
}
