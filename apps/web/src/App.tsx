import React, { useEffect, useRef, useState } from "react";
import { ApiError, createTrip, fetchHealth, fetchTrip, simulateTrip } from "./api";
import { AlertHistoryPanel } from "./components/AlertHistoryPanel";
import { JourneyDashboard } from "./components/JourneyDashboard";
import { JourneyForm } from "./components/JourneyForm";
import { SimulatorPanel } from "./components/SimulatorPanel";
import type {
  CreateTripPayload,
  HealthResponse,
  SimulateResponse,
  SimulatorMode,
  TripResponse,
} from "./types";

export const App: React.FC = () => {
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [healthLoading, setHealthLoading] = useState(true);
  const [apiError, setApiError] = useState<string | null>(null);

  const [trip, setTrip] = useState<TripResponse | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [simulating, setSimulating] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const activeTripGenRef = useRef(0);

  useEffect(() => {
    let cancelled = false;
    setHealthLoading(true);
    fetchHealth()
      .then((res) => {
        if (!cancelled) {
          setHealth(res);
          setApiError(null);
        }
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          const msg = err instanceof Error ? err.message : "Failed to reach backend API";
          setApiError(msg);
        }
      })
      .finally(() => {
        if (!cancelled) {
          setHealthLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, []);

  async function handleCreateTrip(payload: CreateTripPayload) {
    const reqGen = ++activeTripGenRef.current;
    setSubmitting(true);
    setApiError(null);
    try {
      const created = await createTrip(payload);
      if (reqGen === activeTripGenRef.current) {
        setTrip(created);
      }
    } catch (err: unknown) {
      if (reqGen !== activeTripGenRef.current) {
        return;
      }
      if (err instanceof ApiError) {
        setApiError(`${err.code}: ${err.message}`);
      } else {
        setApiError(err instanceof Error ? err.message : "Failed to create journey");
      }
    } finally {
      if (reqGen === activeTripGenRef.current) {
        setSubmitting(false);
      }
    }
  }

  async function handleSimulate(payload: {
    mode: SimulatorMode;
    injected_delay_min?: number;
    drift_min?: number;
    advance_station?: boolean;
    now?: string;
  }): Promise<SimulateResponse> {
    if (!trip) {
      throw new Error("No active trip");
    }
    const reqGen = activeTripGenRef.current;
    setSimulating(true);
    setApiError(null);
    try {
      const res = await simulateTrip(trip.trip_id, payload);
      if (reqGen === activeTripGenRef.current) {
        setTrip(res.trip);
      }
      return res;
    } catch (err: unknown) {
      if (reqGen === activeTripGenRef.current) {
        const msg =
          err instanceof ApiError
            ? `${err.code}: ${err.message}`
            : err instanceof Error
              ? err.message
              : "Simulation request failed";
        setApiError(msg);
      }
      throw err;
    } finally {
      if (reqGen === activeTripGenRef.current) {
        setSimulating(false);
      }
    }
  }

  async function handleRefreshTrip() {
    if (!trip) return;
    const reqGen = activeTripGenRef.current;
    setRefreshing(true);
    setApiError(null);
    try {
      const updated = await fetchTrip(trip.trip_id);
      if (reqGen === activeTripGenRef.current) {
        setTrip(updated);
      }
    } catch (err: unknown) {
      if (reqGen === activeTripGenRef.current) {
        const msg =
          err instanceof ApiError
            ? `${err.code}: ${err.message}`
            : err instanceof Error
              ? err.message
              : "Failed to refresh trip";
        setApiError(msg);
      }
    } finally {
      if (reqGen === activeTripGenRef.current) {
        setRefreshing(false);
      }
    }
  }

  const timetableAvailable = health ? health.timetable.available : false;

  return (
    <div className="app-shell">
      <header className="topbar">
        <div>
          <h1>RAAHI — Fog Mode</h1>
          <p className="muted">Railway Connection Risk &amp; Recovery (Person 2 P0 Demo)</p>
        </div>
        <div className="status-pill">
          {healthLoading ? (
            <span>Checking backend...</span>
          ) : health ? (
            <span>
              Timetable: {health.timetable.available ? `${health.timetable.train_count} trains ready` : "Unavailable"}
            </span>
          ) : (
            <span>Backend offline</span>
          )}
        </div>
      </header>

      <main className="main-stack">
        {!healthLoading && health && !health.timetable.available && (
          <div role="status" className="banner banner-warn">
            Timetable dataset is currently unavailable on the backend. Journey validation and next-service lookup cannot run until it is loaded.
          </div>
        )}

        {apiError && (
          <div role="alert" className="banner banner-error">
            {apiError}
          </div>
        )}

        <JourneyForm
          loading={submitting}
          timetableAvailable={healthLoading ? true : timetableAvailable}
          onSubmit={handleCreateTrip}
        />

        {submitting && (
          <section className="card" aria-busy="true">
            <p>Validating both legs against the railway timetable...</p>
          </section>
        )}

        {!submitting && !trip && (
          <section className="card empty-state" aria-label="Empty State">
            <h2>No Journey Selected</h2>
            <p className="muted">
              Enter Train A, Origin, Transfer, Train B, Destination, and Travel Date above to validate your connection and inspect recovery options.
            </p>
          </section>
        )}

        {trip && (
          <>
            <JourneyDashboard
              trip={trip}
              refreshing={refreshing}
              onRefresh={handleRefreshTrip}
            />
            <SimulatorPanel
              key={trip.trip_id}
              trip={trip}
              busy={simulating}
              onSimulate={handleSimulate}
            />
            <AlertHistoryPanel trip={trip} />
          </>
        )}
      </main>
    </div>
  );
};

export default App;
