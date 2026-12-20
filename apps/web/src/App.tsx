import { LogoMark } from "./components/Logo";
import React, { useEffect, useRef, useState } from "react";
import {
  ApiError,
  createTrip,
  fetchHealth,
  fetchTrip,
  fetchTripAlerts,
  simulateTrip,
} from "./api";
import { AskRaahi } from "./components/AskRaahi";
import { Skyline, Snow } from "./components/Decor";
import { loadMotion, saveMotion, type MotionSettings } from "./utils/motion";
import { AlertHistoryPanel } from "./components/AlertHistoryPanel";
import { JourneyDashboard } from "./components/JourneyDashboard";
import { JourneyForm } from "./components/JourneyForm";
import { ModeBPlanner } from "./components/ModeBPlanner";
import { SimulatorPanel } from "./components/SimulatorPanel";
import { WhatIfRiskSlider } from "./components/WhatIfRiskSlider";
import {
  BackupsView,
  HomeView,
  HowView,
  PageHead,
  SettingsView,
  Sidebar,
  StatusHero,
  WhatWeFound,
  hhmm,
  type ViewId,
} from "./components/AppViews";
import type {
  AlertRecord,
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
  const [alerts, setAlerts] = useState<AlertRecord[] | undefined>(undefined);
  const [alertsLoading, setAlertsLoading] = useState(false);
  const [alertsError, setAlertsError] = useState<string | null>(null);
  const [alertsSource, setAlertsSource] = useState<string | null>(null);
  const [alertsIntegrationStatus, setAlertsIntegrationStatus] = useState<string | null>(null);
  const [alertsMessage, setAlertsMessage] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [simulating, setSimulating] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [isOffline, setIsOffline] = useState(() =>
    typeof navigator !== "undefined" ? !navigator.onLine : false,
  );
  const [plannerMode, setPlannerMode] = useState<"mode_a" | "mode_b">("mode_a");
  const activeTripGenRef = useRef(0);
  const [christmas, setChristmas] = useState<boolean>(() => {
    try {
      return window.localStorage.getItem("raahi.christmas") === "1";
    } catch {
      return false;
    }
  });
  const [motion, setMotion] = useState<MotionSettings>(loadMotion);
  const [view, setView] = useState<ViewId>("home");
  const [alertFilter, setAlertFilter] = useState<"all" | "risk" | "clear" | "stopped">("all");

  useEffect(() => {
    document.documentElement.dataset.theme = christmas ? "christmas" : "everyday";
    try {
      window.localStorage.setItem("raahi.christmas", christmas ? "1" : "0");
    } catch {
      /* private mode: ignore */
    }
  }, [christmas]);

  useEffect(() => {
    saveMotion(motion);
    const b = document.body.classList;
    b.toggle("no-train", !motion.train);
    b.toggle("no-snow", !motion.snow);
    b.toggle("reduce", motion.reduce);
  }, [motion]);

  useEffect(() => {
    const onOnline = () => setIsOffline(false);
    const onOffline = () => setIsOffline(true);
    window.addEventListener("online", onOnline);
    window.addEventListener("offline", onOffline);
    return () => {
      window.removeEventListener("online", onOnline);
      window.removeEventListener("offline", onOffline);
    };
  }, []);

  useEffect(() => {
    let cancelled = false;
    setHealthLoading(true);
    // The AWS API can take several seconds to load its data on a cold start, so a first
    // timeout or server error is retried twice before the page shows the backend as offline.
    const fetchHealthWithRetry = async (attemptsLeft = 2): Promise<Awaited<ReturnType<typeof fetchHealth>>> => {
      try {
        return await fetchHealth();
      } catch (err) {
        const coldStart = err instanceof ApiError && (err.code === "TIMEOUT" || err.status >= 500);
        if (cancelled || attemptsLeft <= 0 || !coldStart) throw err;
        await new Promise((resolve) => setTimeout(resolve, 3000));
        return fetchHealthWithRetry(attemptsLeft - 1);
      }
    };
    fetchHealthWithRetry()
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

  async function loadAlerts(tripId: string, reqGen: number) {
    setAlertsLoading(true);
    setAlertsError(null);
    try {
      const res = await fetchTripAlerts(tripId);
      if (reqGen !== activeTripGenRef.current) return;
      setAlerts(res.alerts);
      setAlertsSource(res.source ?? null);
      setAlertsIntegrationStatus(res.integration_status ?? null);
      setAlertsMessage(res.message ?? null);
    } catch (err: unknown) {
      if (reqGen !== activeTripGenRef.current) return;
      const msg =
        err instanceof ApiError
          ? `${err.code}: ${err.message}`
          : err instanceof Error
            ? err.message
            : "Failed to load alerts";
      setAlertsError(msg);
    } finally {
      if (reqGen === activeTripGenRef.current) {
        setAlertsLoading(false);
      }
    }
  }

  async function handleCreateTrip(payload: CreateTripPayload) {
    const reqGen = ++activeTripGenRef.current;
    setSubmitting(true);
    setApiError(null);
    setAlerts(undefined);
    setAlertsError(null);
    try {
      const created = await createTrip(payload);
      if (reqGen === activeTripGenRef.current) {
        setTrip(created);
        setView("trip");
        void loadAlerts(created.trip_id, reqGen);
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
        void loadAlerts(res.trip.trip_id, reqGen);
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
        void loadAlerts(updated.trip_id, reqGen);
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
  const allAlerts = alerts ?? trip?.alerts ?? [];
  const filteredAlerts = allAlerts.filter((a) => {
    const text = `${a.kind ?? ""} ${a.subject ?? ""} ${a.message ?? ""}`.toLowerCase();
    if (alertFilter === "risk") return String(a.level).toUpperCase() !== "GREEN";
    if (alertFilter === "clear") return String(a.level).toUpperCase() === "GREEN";
    if (alertFilter === "stopped") return /silent|stopped|no update|lost/.test(text);
    return true;
  });
  const latestAlert = [...allAlerts].sort((x, y) => String(y.sent_at).localeCompare(String(x.sent_at)))[0];
  const show = (v: ViewId) => (view === v ? "view on" : "view");
  const statusPill = (
    <div className="status-pill">
      <span
        className={`dot${healthLoading ? " off" : health ? (health.timetable.available ? "" : " bad") : " bad"}`}
        aria-hidden="true"
      />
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
  );

  return (
    <div className="app">
      {christmas && <Snow />}
      <Sidebar
        view={view}
        alertCount={allAlerts.length}
        christmas={christmas}
        onChange={(v) => {
          setView(v);
        }}
      />
      <main className="content">
        <div className="mobtop">
          <LogoMark size={30} />
          <span className="logo-name">RAAHI</span>
          <span className="topbar-spacer" />
          <button
            type="button"
            className="chip"
            aria-label="Switch theme"
            onClick={() => setChristmas(!christmas)}
          >
            {christmas ? "Midnight Express" : "Heritage Express"}
          </button>
        </div>
        <div className="top-status">
          <span className="chip chip-theme">{christmas ? "MIDNIGHT EXPRESS \u00B7 CHRISTMAS" : "HERITAGE EXPRESS \u00B7 EVERYDAY"}</span>
          {statusPill}
        </div>
        {christmas && <Skyline />}

        {isOffline && (
          <div role="status" className="banner banner-warn">
            Browser offline: UI shell is running locally, but backend API and AWS risk/alert services are unreachable.
          </div>
        )}

        {!healthLoading && !health && (
          <div role="status" className="banner banner-error banner-retry">
            <span>
              Backend API disconnected: could not reach the RAAHI server to load timetable readiness.
              {apiError && <small className="muted"> ({apiError})</small>}
            </span>
            <button type="button" className="btn-secondary" onClick={() => window.location.reload()}>
              Retry
            </button>
          </div>
        )}

        {!healthLoading && health && !health.timetable.available && (
          <div role="status" className="banner banner-warn">
            Timetable dataset is currently unavailable on the backend. Journey validation and next-service lookup cannot run until it is loaded.
          </div>
        )}

        {!healthLoading &&
          health?.timetable.quality &&
          health.timetable.quality.broken_trains > health.timetable.quality.placeholder_trains && (
            <div role="status" className="banner banner-warn">
              Timetable quality notice: {health.timetable.quality.warnings.join(" ")}
            </div>
          )}

        {apiError && (healthLoading || health) && (
          <div role="alert" className="banner banner-error">
            {apiError}
          </div>
        )}

        {view === "home" && <HomeView trip={trip} alerts={alerts} onGo={setView} />}

        {/* Add trip (always mounted so the planner keeps its state) */}
        <section className={show("add")} aria-label="Add trip">
          <PageHead title="Add a trip" sub="Tell us your two trains. We handle the rest." />
          <div className="steps" aria-hidden="true">
            <span className="d" />
            <span className={submitting || trip ? "d" : ""} />
            <span className={trip ? "d" : ""} />
          </div>
          <div className="grid-2 backups-grid">
            <div className="main-stack">
              <div className="mode-tabs" role="tablist" aria-label="Journey Planning Mode">
                <button
                  type="button"
                  role="tab"
                  aria-selected={plannerMode === "mode_a"}
                  className={plannerMode === "mode_a" ? "btn-primary" : "btn-secondary"}
                  onClick={() => setPlannerMode("mode_a")}
                >
                  Mode A: Manual Two-Leg
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={plannerMode === "mode_b"}
                  className={plannerMode === "mode_b" ? "btn-primary" : "btn-secondary"}
                  onClick={() => setPlannerMode("mode_b")}
                >
                  Mode B: Find Trains
                </button>
              </div>

              {plannerMode === "mode_a" ? (
                <JourneyForm
                  loading={submitting}
                  timetableAvailable={healthLoading ? true : timetableAvailable}
                  onSubmit={handleCreateTrip}
                />
              ) : (
                <ModeBPlanner
                  timetableAvailable={healthLoading ? true : timetableAvailable}
                  isOffline={isOffline}
                  submittingTrip={submitting}
                  onSelectTwoLegCandidate={handleCreateTrip}
                />
              )}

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
            </div>
            <WhatWeFound trip={trip} />
          </div>
        </section>

        {/* Trip status */}
        <section className={show("trip")} aria-label="Trip status">
          {trip ? (
            <>
              <PageHead
                kicker={`Your trip · ${trip.itinerary.travel_date}`}
                title={`${trip.itinerary.leg_a.origin_name} → ${trip.itinerary.transfer.station_name} → ${trip.itinerary.leg_b.destination_name}`}
                sub="2 trains, 1 change"
                right={<span className="chip">● Watching · every 15 min</span>}
              />
              <StatusHero trip={trip} />
              <div className="main-stack">
                <JourneyDashboard trip={trip} refreshing={refreshing} onRefresh={handleRefreshTrip} />
                <WhatIfRiskSlider trip={trip} isOffline={isOffline} />
                <SimulatorPanel key={trip.trip_id} trip={trip} busy={simulating} onSimulate={handleSimulate} />
              </div>
            </>
          ) : (
            <>
              <PageHead title="Trip status" sub="Your connection, watched." />
              <section className="card empty-state">
                <h2>No trip yet</h2>
                <p className="muted">Add your two trains first, then this page fills in from your trip.</p>
                <button type="button" className="btn-primary" onClick={() => setView("add")}>
                  Add a trip
                </button>
              </section>
            </>
          )}
        </section>

        {/* Alerts */}
        <section className={show("alerts")} aria-label="Alerts">
          <PageHead title="Alerts" sub="We email you only when the risk goes up." />
          {trip ? (
            <>
              <div className="seg seg-live" role="group" aria-label="Filter alerts">
                {(
                  [
                    ["all", "All"],
                    ["risk", "Risk alerts"],
                    ["clear", "All clear"],
                    ["stopped", "Updates stopped"],
                  ] as const
                ).map(([id, label]) => (
                  <button key={id} type="button" className={alertFilter === id ? "on" : ""} onClick={() => setAlertFilter(id)}>
                    {label}
                  </button>
                ))}
              </div>
              <div className="grid-2 backups-grid">
                <AlertHistoryPanel
                  trip={trip}
                  alerts={filteredAlerts}
                  loading={alertsLoading}
                  error={alertsError}
                  source={alertsSource}
                  integrationStatus={alertsIntegrationStatus}
                  message={alertsMessage}
                  isOffline={isOffline}
                  filteredOutCount={allAlerts.length - filteredAlerts.length}
                  onRefreshAlerts={() => loadAlerts(trip.trip_id, activeTripGenRef.current)}
                />
                <section className="card">
                  <h3 className="card-title">What the email looks like</h3>
                  <p className="muted sub">Plain words, one action</p>
                  <div className="email">
                    <div className="email-h">
                      From RAAHI · Subject: {latestAlert?.subject ?? `Your ${trip.itinerary.transfer.station_name} connection`}
                    </div>
                    <div className="email-b">
                      <p>{latestAlert?.message ?? "Emails go out when the risk goes up, with the backup train and the time to decide by."}</p>
                      {trip.decision_deadline && (
                        <p>
                          Decide by <b>{hhmm(trip.decision_deadline)}</b>.
                        </p>
                      )}
                      <div className="tiny">Decision support only. RAAHI does not book or confirm seats.</div>
                    </div>
                  </div>
                </section>
              </div>
            </>
          ) : (
            <section className="card empty-state">
              <h2>No alerts yet</h2>
              <p className="muted">Add a trip first. Alerts for it show up here.</p>
              <button type="button" className="btn-primary" onClick={() => setView("add")}>
                Add a trip
              </button>
            </section>
          )}
        </section>

        {view === "backups" && <BackupsView trip={trip} onGoAdd={() => setView("add")} />}
        {view === "how" && <HowView />}
        {view === "settings" && <SettingsView
            trip={trip}
            christmas={christmas}
            onChristmas={setChristmas}
            motion={motion}
            onMotion={(k, v) => setMotion((m) => ({ ...m, [k]: v }))}
          />}
      </main>
      <AskRaahi tripId={trip?.trip_id ?? null} isOffline={isOffline} />
    </div>
  );
};

export default App;
