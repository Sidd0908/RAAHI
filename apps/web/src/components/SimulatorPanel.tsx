import React, { useEffect, useState } from "react";
import type { SimulateResponse, SimulatorMode, TripResponse } from "../types";

interface SimulatorPanelProps {
  trip: TripResponse;
  busy: boolean;
  onSimulate: (payload: {
    mode: SimulatorMode;
    injected_delay_min?: number;
    drift_min?: number;
    advance_station?: boolean;
    now?: string;
  }) => Promise<SimulateResponse>;
}

export const SimulatorPanel: React.FC<SimulatorPanelProps> = ({
  trip,
  busy,
  onSimulate,
}) => {
  const [mode, setMode] = useState<SimulatorMode>(trip.simulator.mode);
  const [injectedDelay, setInjectedDelay] = useState("45");
  const [advanceStation, setAdvanceStation] = useState(false);
  const [simClockOffsetMin, setSimClockOffsetMin] = useState(0);
  const [lastNote, setLastNote] = useState<string | null>(null);
  const [simError, setSimError] = useState<string | null>(null);

  useEffect(() => {
    setMode(trip.simulator.mode);
    setInjectedDelay("45");
    setAdvanceStation(false);
    setSimClockOffsetMin(0);
    setLastNote(null);
    setSimError(null);
  }, [trip.trip_id]);

  function getSyntheticIso(offsetMin: number): string {
    const baseMs = Date.parse(trip.itinerary.leg_a.scheduled_arrival) - 180 * 60_000;
    return formatOffsetIst(baseMs + offsetMin * 60_000);
  }

  async function runSimulation(selectedMode: SimulatorMode, withInjection: boolean) {
    setSimError(null);
    let parsedDelay: number | undefined;
    if (selectedMode === "jump" || withInjection) {
      const trimmed = injectedDelay.trim();
      const num = Number(trimmed);
      if (!trimmed || !Number.isInteger(num)) {
        setSimError("Injected delay delta must be a whole number of minutes.");
        return;
      }
      parsedDelay = num;
    }

    const nextOffset = Math.max(simClockOffsetMin, trip.simulator.tick_count * 15) + 15;
    const simIso = getSyntheticIso(nextOffset);

    const payload: {
      mode: SimulatorMode;
      injected_delay_min?: number;
      drift_min?: number;
      advance_station?: boolean;
      now?: string;
    } = {
      mode: selectedMode,
      advance_station: advanceStation,
      now: simIso,
    };

    if (parsedDelay !== undefined) {
      payload.injected_delay_min = parsedDelay;
    } else if (selectedMode === "normal") {
      payload.drift_min = 5;
    }

    const res = await onSimulate(payload);
    setSimClockOffsetMin(nextOffset);
    setMode(selectedMode);
    setLastNote(res.simulation.note);
  }

  const activeSyntheticClock =
    trip.simulator.tick_count > 0 ? trip.evaluated_at : getSyntheticIso(simClockOffsetMin);

  return (
    <section className="card sim-zone" aria-label="Disruption Simulator">
      <div className="card-header">
        <div>
          <h2>Patchy-Feed Disruption Simulator</h2>
          <p className="muted">
            Simulated events carry <code>source = &quot;simulated&quot;</code> and emit local{" "}
            <code>DisruptionInjected</code> events. Synthetic clock:{" "}
            <strong>{activeSyntheticClock}</strong>
          </p>
        </div>
        <span className="badge badge-sim">SIMULATED CONTROLS</span>
      </div>

      <div className="sim-modes">
        {(["normal", "patchy", "blackout", "jump"] as SimulatorMode[]).map((m) => (
          <button
            key={m}
            type="button"
            disabled={busy}
            onClick={() => runSimulation(m, m === "jump")}
            className={mode === m ? "btn-primary" : "btn-secondary"}
          >
            Run {m.charAt(0).toUpperCase() + m.slice(1)} Tick
          </button>
        ))}
      </div>

      <div className="grid-2 sim-controls">
        <label>
          Injected Delay Delta (minutes added to latest delay)
          <input
            type="number"
            name="injected_delay_min"
            value={injectedDelay}
            onChange={(e) => setInjectedDelay(e.target.value)}
          />
        </label>

        <div className="sim-inject-actions">
          <label className="checkbox-row">
            <input
              type="checkbox"
              checked={advanceStation}
              onChange={(e) => setAdvanceStation(e.target.checked)}
            />
            Advance train to next stop on tick
          </label>
          <button
            type="button"
            disabled={busy}
            className="btn-warn"
            onClick={() => runSimulation("jump", true)}
          >
            Inject Delay Spike
          </button>
        </div>
      </div>

      {simError && (
        <div role="alert" className="banner banner-error">
          {simError}
        </div>
      )}

      {lastNote && <div className="banner banner-sim">{lastNote}</div>}

      <div className="muted sim-meta">
        Ticks: {trip.simulator.tick_count} | Emitted events: {trip.simulator.emitted_count} |
        Local DisruptionInjected evaluations: {trip.evaluation_meta.evaluation_count} | Store:{" "}
        {trip.simulator.storage_mode ?? "in_memory"} (non-durable)
      </div>

      {trip.simulator.status_events && trip.simulator.status_events.length > 0 && (
        <div className="subcard">
          <h3>Recorded Simulated Status Events ({trip.simulator.status_events.length})</h3>
          <ul className="services-list">
            {[...trip.simulator.status_events].reverse().slice(0, 5).map((evt, idx) => (
              <li key={`${evt.reported_at}-${idx}`}>
                <code>{evt.series_key}</code> — <strong>{evt.delay_min} min</strong> at{" "}
                <strong>{evt.last_station}</strong> ({evt.reported_at}, source: {evt.source})
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
};

function formatOffsetIst(utcMs: number): string {
  const istMs = utcMs + 330 * 60_000;
  const d = new Date(istMs);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())}T${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}:00+05:30`;
}
