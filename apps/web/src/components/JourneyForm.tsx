import React, { useState } from "react";
import { searchStations } from "../api";
import type { BufferProfile, CreateTripPayload, StationSearchItem, TransferType } from "../types";
import { todayIst } from "../utils/format";

export const BUFFER_PRESETS: Record<Exclude<TransferType, "custom">, { label: string; profile: BufferProfile }> = {
  same_platform: {
    label: "Same platform / short walk (8 / 12 / 20 min)",
    profile: { min: 8, typical: 12, max: 20 },
  },
  different_platform: {
    label: "Different platform (15 / 25 / 35 min)",
    profile: { min: 15, typical: 25, max: 35 },
  },
  big_junction: {
    label: "Big junction (20 / 35 / 50 min)",
    profile: { min: 20, typical: 35, max: 50 },
  },
};

interface JourneyFormProps {
  loading: boolean;
  timetableAvailable: boolean;
  onSubmit: (payload: CreateTripPayload) => Promise<void>;
}

export const JourneyForm: React.FC<JourneyFormProps> = ({
  loading,
  timetableAvailable,
  onSubmit,
}) => {
  const [trainA, setTrainA] = useState("13009");
  const [originStation, setOriginStation] = useState("HWH");
  const [transferStation, setTransferStation] = useState("BE");
  const [trainB, setTrainB] = useState("14205");
  const [destinationStation, setDestinationStation] = useState("DLI");
  const [travelDate, setTravelDate] = useState(() => todayIst());
  const [email, setEmail] = useState("");
  const [transferType, setTransferType] = useState<TransferType>("different_platform");
  const [allowNextDay, setAllowNextDay] = useState(false);

  const [customMin, setCustomMin] = useState("15");
  const [customTyp, setCustomTyp] = useState("25");
  const [customMax, setCustomMax] = useState("35");
  const [formError, setFormError] = useState<string | null>(null);

  const [stationResults, setStationResults] = useState<StationSearchItem[]>([]);
  const [stationQuery, setStationQuery] = useState("");
  const [stationSearchError, setStationSearchError] = useState<string | null>(null);
  const [stationTargetField, setStationTargetField] = useState<
    "origin" | "transfer" | "destination"
  >("origin");

  async function handleStationSearch(e: React.FormEvent) {
    e.preventDefault();
    setStationSearchError(null);
    if (!stationQuery.trim()) {
      setStationResults([]);
      return;
    }
    try {
      const res = await searchStations(stationQuery.trim(), 8);
      setStationResults(res.stations);
      if (res.stations.length === 0) {
        setStationSearchError(`No stations matched "${stationQuery.trim()}".`);
      }
    } catch (err: unknown) {
      setStationResults([]);
      setStationSearchError(
        err instanceof Error ? err.message : "Failed to search stations.",
      );
    }
  }

  function applyStationCode(code: string) {
    if (stationTargetField === "origin") {
      setOriginStation(code);
    } else if (stationTargetField === "transfer") {
      setTransferStation(code);
    } else {
      setDestinationStation(code);
    }
  }

  function applyPreset(nextType: TransferType) {
    setTransferType(nextType);
    if (nextType !== "custom") {
      const p = BUFFER_PRESETS[nextType].profile;
      setCustomMin(String(p.min));
      setCustomTyp(String(p.typical));
      setCustomMax(String(p.max));
    }
  }

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setFormError(null);

    if (
      !trainA.trim() ||
      !originStation.trim() ||
      !transferStation.trim() ||
      !trainB.trim() ||
      !destinationStation.trim() ||
      !travelDate.trim()
    ) {
      setFormError("Please fill in Train A, Origin, Transfer, Train B, Destination, and Travel Date.");
      return;
    }

    if (originStation.trim().toUpperCase() === transferStation.trim().toUpperCase()) {
      setFormError("Origin station and Transfer station must be different.");
      return;
    }
    if (transferStation.trim().toUpperCase() === destinationStation.trim().toUpperCase()) {
      setFormError("Transfer station and Destination station must be different.");
      return;
    }

    const payload: CreateTripPayload = {
      train_a: trainA.trim(),
      origin_station: originStation.trim().toUpperCase(),
      transfer_station: transferStation.trim().toUpperCase(),
      train_b: trainB.trim(),
      destination_station: destinationStation.trim().toUpperCase(),
      travel_date: travelDate.trim(),
      transfer_type: transferType,
      allow_next_day_transfer: allowNextDay,
    };

    if (email.trim()) {
      payload.email = email.trim();
    }

    if (transferType === "custom") {
      const min = Number(customMin);
      const typical = Number(customTyp);
      const max = Number(customMax);
      if (
        !Number.isInteger(min) ||
        !Number.isInteger(typical) ||
        !Number.isInteger(max) ||
        min < 0 ||
        min > typical ||
        typical > max
      ) {
        setFormError("Custom buffer must satisfy whole minutes 0 <= min <= typical <= max.");
        return;
      }
      payload.custom_buffer = { min, typical, max };
    }

    await onSubmit(payload);
  }

  return (
    <section className="card" aria-label="Journey Entry">
      <div className="card-header">
        <h2>Plan Two-Leg Journey (Mode A)</h2>
        <span className="tag">Manual Train Selection</span>
      </div>

      <form onSubmit={handleSubmit} noValidate className="journey-form">
        <div className="grid-3">
          <label>
            Train A (5-digit)
            <input
              name="train_a"
              value={trainA}
              onChange={(e) => setTrainA(e.target.value)}
              placeholder="13009"
            />
          </label>
          <label>
            Origin Station Code
            <input
              name="origin_station"
              value={originStation}
              onChange={(e) => setOriginStation(e.target.value)}
              placeholder="HWH"
            />
          </label>
          <label>
            Transfer Station Code
            <input
              name="transfer_station"
              value={transferStation}
              onChange={(e) => setTransferStation(e.target.value)}
              placeholder="BE"
            />
          </label>

          <label>
            Train B (5-digit)
            <input
              name="train_b"
              value={trainB}
              onChange={(e) => setTrainB(e.target.value)}
              placeholder="14205"
            />
          </label>
          <label>
            Destination Station Code
            <input
              name="destination_station"
              value={destinationStation}
              onChange={(e) => setDestinationStation(e.target.value)}
              placeholder="DLI"
            />
          </label>
          <label>
            Travel Date (Board Train A)
            <input
              type="date"
              name="travel_date"
              value={travelDate}
              onChange={(e) => setTravelDate(e.target.value)}
            />
          </label>
        </div>

        <div className="grid-2">
          <label>
            Transfer Buffer Profile
            <select
              name="transfer_type"
              value={transferType}
              onChange={(e) => applyPreset(e.target.value as TransferType)}
            >
              {Object.entries(BUFFER_PRESETS).map(([key, cfg]) => (
                <option key={key} value={key}>
                  {cfg.label}
                </option>
              ))}
              <option value="custom">Custom buffer override</option>
            </select>
            <small className="hint">
              Application assumption (not authoritative station data).
            </small>
          </label>

          <label>
            Alert Email (optional)
            <input
              type="email"
              name="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="passenger@example.com"
            />
          </label>
        </div>

        {transferType === "custom" && (
          <div className="grid-3">
            <label>
              Min Buffer (min)
              <input
                type="number"
                min={0}
                name="custom_min"
                value={customMin}
                onChange={(e) => setCustomMin(e.target.value)}
              />
            </label>
            <label>
              Typical Buffer (min)
              <input
                type="number"
                min={0}
                name="custom_typical"
                value={customTyp}
                onChange={(e) => setCustomTyp(e.target.value)}
              />
            </label>
            <label>
              Max Buffer (min)
              <input
                type="number"
                min={0}
                name="custom_max"
                value={customMax}
                onChange={(e) => setCustomMax(e.target.value)}
              />
            </label>
          </div>
        )}

        <label className="checkbox-row">
          <input
            type="checkbox"
            checked={allowNextDay}
            onChange={(e) => setAllowNextDay(e.target.checked)}
          />
          Allow overnight Train B departure after midnight (+1 day at transfer)
        </label>

        {formError && (
          <div role="alert" className="banner banner-error">
            {formError}
          </div>
        )}

        <div className="actions-row">
          <button type="submit" disabled={loading || !timetableAvailable} className="btn-primary">
            {loading ? "Validating Journey..." : "Validate & Track Journey"}
          </button>
          {!timetableAvailable && (
            <p className="muted" role="note">Unavailable until the timetable is loaded: check the backend, then use Retry above.</p>
          )}
        </div>
      </form>

      <div className="station-helper">
        <form onSubmit={handleStationSearch} className="station-search-row">
          <select
            aria-label="Apply station selection to"
            value={stationTargetField}
            onChange={(e) =>
              setStationTargetField(
                e.target.value as "origin" | "transfer" | "destination",
              )
            }
          >
            <option value="origin">Fill Origin</option>
            <option value="transfer">Fill Transfer</option>
            <option value="destination">Fill Destination</option>
          </select>
          <input
            aria-label="Lookup station code"
            value={stationQuery}
            onChange={(e) => setStationQuery(e.target.value)}
            placeholder="Lookup station code or name (e.g., Bareilly, Lucknow)"
          />
          <button type="submit" className="btn-secondary">
            Search Stations
          </button>
        </form>
        {stationSearchError && (
          <div role="alert" className="banner banner-error">
            {stationSearchError}
          </div>
        )}
        {stationResults.length > 0 && (
          <ul className="station-chips">
            {stationResults.map((st) => (
              <li key={st.station_code}>
                <button
                  type="button"
                  className="btn-secondary station-pick-btn"
                  onClick={() => applyStationCode(st.station_code)}
                >
                  <strong>{st.station_code}</strong> — {st.station_name || "(name missing)"}
                  {st.zone ? ` (${st.zone})` : ""}
                </button>
                {st.ambiguous_name && <span className="badge badge-warn">Ambiguous name</span>}
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  );
};
