import React, { useEffect, useRef, useState } from "react";
import { ApiError, evaluateWhatIfRisk, planJourneys, searchStations } from "../api";
import type {
  CreateTripPayload,
  PlanJourneysResponse,
  PlannedJourneyCandidate,
  PlannedTransfer,
  RiskApiRequest,
  RiskAssessment,
  RiskLabel,
  StationSearchItem,
  TransferType,
} from "../types";
import { formatDuration, formatIst, riskSeverity, worstRiskLabel } from "../utils/format";
import { BUFFER_PRESETS } from "./JourneyForm";
import { todayIst } from "../utils/format";

interface ModeBPlannerProps {
  timetableAvailable: boolean;
  isOffline?: boolean;
  submittingTrip: boolean;
  onSelectTwoLegCandidate: (payload: CreateTripPayload) => Promise<void>;
}

interface TransferRiskEntry {
  loading: boolean;
  assessment: RiskAssessment | null;
  error: string | null;
}

const PRESET_TYPES = new Set(["same_platform", "different_platform", "big_junction"]);
const RELIABILITY_ORDER: Record<string, number> = {
  direct: 0,
  comfortable: 1,
  moderate: 2,
  tight: 3,
};

function buildTransferRiskPayload(xfer: PlannedTransfer): RiskApiRequest {
  const transferPayload: RiskApiRequest["transfer"] = {
    transfer_id: xfer.transfer_id,
    station_code: xfer.station_code,
    arriving_train: xfer.arriving_train,
    departing_train: xfer.departing_train,
    scheduled_arrival: xfer.scheduled_arrival,
    scheduled_departure: xfer.scheduled_departure,
  };
  if (PRESET_TYPES.has(xfer.transfer_type)) {
    transferPayload.transfer_type = xfer.transfer_type;
  }
  if (
    xfer.buffer_profile &&
    xfer.buffer_profile.min >= 0 &&
    xfer.buffer_profile.max <= 180
  ) {
    transferPayload.buffer_profile = xfer.buffer_profile;
  }
  return {
    transfer: transferPayload,
    status: null,
    what_if_delay_min: 0,
  };
}

export const ModeBPlanner: React.FC<ModeBPlannerProps> = ({
  timetableAvailable,
  isOffline = false,
  submittingTrip,
  onSelectTwoLegCandidate,
}) => {
  const [originStation, setOriginStation] = useState("HWH");
  const [destinationStation, setDestinationStation] = useState("DLI");
  const [travelDate, setTravelDate] = useState(() => todayIst());
  const [departureAfter, setDepartureAfter] = useState("");
  const [maxTransfers, setMaxTransfers] = useState<number>(2);
  const [transferType, setTransferType] = useState<TransferType>("different_platform");
  const [email, setEmail] = useState("");

  const [customMin, setCustomMin] = useState("15");
  const [customTyp, setCustomTyp] = useState("25");
  const [customMax, setCustomMax] = useState("35");

  const [planning, setPlanning] = useState(false);
  const [planError, setPlanError] = useState<string | null>(null);
  const [planResult, setPlanResult] = useState<PlanJourneysResponse | null>(null);

  const [transferRisks, setTransferRisks] = useState<Record<string, TransferRiskEntry>>({});

  const [stationQuery, setStationQuery] = useState("");
  const [stationTargetField, setStationTargetField] = useState<"origin" | "destination">("origin");
  const [stationResults, setStationResults] = useState<StationSearchItem[]>([]);
  const [stationSearchError, setStationSearchError] = useState<string | null>(null);

  const riskRunGenRef = useRef(0);
  const abortControllersRef = useRef<AbortController[]>([]);

  useEffect(() => {
    return () => {
      for (const ctrl of abortControllersRef.current) {
        ctrl.abort();
      }
      abortControllersRef.current = [];
    };
  }, []);

  function applyPreset(nextType: TransferType) {
    setTransferType(nextType);
    if (nextType !== "custom") {
      const p = BUFFER_PRESETS[nextType].profile;
      setCustomMin(String(p.min));
      setCustomTyp(String(p.typical));
      setCustomMax(String(p.max));
    }
  }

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
      setStationSearchError(err instanceof Error ? err.message : "Failed to search stations.");
    }
  }

  async function evaluateCandidateTransfers(
    candidates: PlannedJourneyCandidate[],
    gen: number,
  ) {
    for (const ctrl of abortControllersRef.current) {
      ctrl.abort();
    }
    abortControllersRef.current = [];

    const allTransfers = candidates.flatMap((c) => c.transfers);
    if (allTransfers.length === 0) {
      setTransferRisks({});
      return;
    }

    if (isOffline) {
      const offlineMap: Record<string, TransferRiskEntry> = {};
      for (const xfer of allTransfers) {
        offlineMap[xfer.transfer_id] = {
          loading: false,
          assessment: null,
          error: "Offline: /api/risk cannot be reached while offline.",
        };
      }
      setTransferRisks(offlineMap);
      return;
    }

    const initialMap: Record<string, TransferRiskEntry> = {};
    for (const xfer of allTransfers) {
      initialMap[xfer.transfer_id] = { loading: true, assessment: null, error: null };
    }
    setTransferRisks(initialMap);

    await Promise.all(
      allTransfers.map(async (xfer) => {
        const controller = new AbortController();
        abortControllersRef.current.push(controller);
        try {
          const res = await evaluateWhatIfRisk(buildTransferRiskPayload(xfer), {
            signal: controller.signal,
          });
          if (gen !== riskRunGenRef.current) return;
          setTransferRisks((prev) => ({
            ...prev,
            [xfer.transfer_id]: {
              loading: false,
              assessment: res.risk,
              error: null,
            },
          }));
        } catch (err: unknown) {
          if (gen !== riskRunGenRef.current) return;
          if (err instanceof Error && err.name === "AbortError") return;
          const msg =
            err instanceof ApiError
              ? `${err.code}: ${err.message}`
              : err instanceof Error
                ? err.message
                : "Risk service unavailable.";
          setTransferRisks((prev) => ({
            ...prev,
            [xfer.transfer_id]: {
              loading: false,
              assessment: null,
              error: msg,
            },
          }));
        }
      }),
    );
  }

  async function handleSearchSubmit(e: React.FormEvent) {
    e.preventDefault();
    setPlanError(null);

    if (!originStation.trim() || !destinationStation.trim() || !travelDate.trim()) {
      setPlanError("Please fill in Origin, Destination, and Travel Date.");
      return;
    }
    if (originStation.trim().toUpperCase() === destinationStation.trim().toUpperCase()) {
      setPlanError("Origin station and Destination station must be different.");
      return;
    }

    const payload: Parameters<typeof planJourneys>[0] = {
      origin_station: originStation.trim().toUpperCase(),
      destination_station: destinationStation.trim().toUpperCase(),
      travel_date: travelDate.trim(),
      max_transfers: maxTransfers,
      transfer_type: transferType,
    };

    if (departureAfter.trim()) {
      payload.departure_after = departureAfter.trim();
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
        setPlanError("Custom buffer must satisfy whole minutes 0 <= min <= typical <= max.");
        return;
      }
      payload.custom_buffer = { min, typical, max };
    }

    const gen = ++riskRunGenRef.current;
    setPlanning(true);
    try {
      const res = await planJourneys(payload);
      if (gen !== riskRunGenRef.current) return;
      setPlanResult(res);
      void evaluateCandidateTransfers(res.candidates, gen);
    } catch (err: unknown) {
      if (gen !== riskRunGenRef.current) return;
      setPlanResult(null);
      setPlanError(
        err instanceof ApiError
          ? `${err.code}: ${err.message}`
          : err instanceof Error
            ? err.message
            : "Failed to plan journeys.",
      );
    } finally {
      if (gen === riskRunGenRef.current) {
        setPlanning(false);
      }
    }
  }

  function getCandidateWorstRisk(candidate: PlannedJourneyCandidate): RiskLabel | null {
    if (candidate.transfer_count === 0) return null;
    const entries = candidate.transfers.map((x) => transferRisks[x.transfer_id]);
    const labels = entries
      .map((e) => e?.assessment?.risk_label)
      .filter((lbl): lbl is RiskLabel => Boolean(lbl));
    if (labels.length < candidate.transfers.length) return null;
    return worstRiskLabel(labels);
  }

  function getOrderedCandidates(candidates: PlannedJourneyCandidate[]): PlannedJourneyCandidate[] {
    return [...candidates].sort((a, b) => {
      if (a.arrival_time !== b.arrival_time) {
        return a.arrival_time < b.arrival_time ? -1 : 1;
      }
      if (a.transfer_count !== b.transfer_count) {
        return a.transfer_count - b.transfer_count;
      }
      const relA = RELIABILITY_ORDER[a.buffer_reliability] ?? 4;
      const relB = RELIABILITY_ORDER[b.buffer_reliability] ?? 4;
      if (relA !== relB) {
        return relA - relB;
      }
      const slackA = a.min_buffer_slack_min ?? Number.MAX_SAFE_INTEGER;
      const slackB = b.min_buffer_slack_min ?? Number.MAX_SAFE_INTEGER;
      if (slackA !== slackB) {
        return slackB - slackA;
      }
      const riskA = getCandidateWorstRisk(a);
      const riskB = getCandidateWorstRisk(b);
      if (riskA && riskB && riskA !== riskB) {
        return riskSeverity(riskA) - riskSeverity(riskB);
      }
      return a.rank - b.rank;
    });
  }

  function renderJourneyRiskBadge(candidate: PlannedJourneyCandidate) {
    if (candidate.transfer_count === 0) {
      return <span className="badge badge-neutral">Direct (no transfer risk)</span>;
    }
    const entries = candidate.transfers.map((x) => transferRisks[x.transfer_id]);
    const anyLoading = entries.some((e) => !e || e.loading);
    if (anyLoading) {
      return <span className="badge badge-neutral">Checking risk...</span>;
    }
    const labels = entries
      .map((e) => e?.assessment?.risk_label)
      .filter((lbl): lbl is RiskLabel => Boolean(lbl));
    if (labels.length < candidate.transfers.length) {
      return <span className="badge badge-warn">Risk unavailable</span>;
    }
    const worst = worstRiskLabel(labels);
    if (!worst) {
      return <span className="badge badge-warn">Risk unavailable</span>;
    }
    return (
      <span className={`badge badge-risk-${worst.toLowerCase()}`}>
        Journey Risk: {worst}
      </span>
    );
  }

  function handleSelectCandidate(candidate: PlannedJourneyCandidate) {
    if (!candidate.monitoring_eligible || !candidate.handoff_payload) {
      return;
    }
    const handoff: CreateTripPayload = {
      ...candidate.handoff_payload,
      ...(email.trim() ? { email: email.trim() } : {}),
    };
    void onSelectTwoLegCandidate(handoff);
  }

  return (
    <section className="card" aria-label="Find Trains Mode B">
      <div className="card-header">
        <div>
          <h2>Find Trains (Mode B — RAPTOR Planner)</h2>
          <p className="muted">
            Search 0-, 1-, and 2-transfer routes ranked deterministically by arrival time,
            transfer count, and buffer reliability.
          </p>
        </div>
        <span className="tag">0–2 Transfers</span>
      </div>

      <form onSubmit={handleSearchSubmit} noValidate className="journey-form">
        <div className="grid-3">
          <label>
            Origin Station Code
            <input
              name="modeb_origin_station"
              value={originStation}
              onChange={(e) => setOriginStation(e.target.value)}
              placeholder="HWH"
            />
          </label>
          <label>
            Destination Station Code
            <input
              name="modeb_destination_station"
              value={destinationStation}
              onChange={(e) => setDestinationStation(e.target.value)}
              placeholder="DLI"
            />
          </label>
          <label>
            Travel Date
            <input
              type="date"
              name="modeb_travel_date"
              value={travelDate}
              onChange={(e) => setTravelDate(e.target.value)}
            />
          </label>
        </div>

        <div className="grid-3">
          <label>
            Max Transfers
            <select
              name="modeb_max_transfers"
              value={String(maxTransfers)}
              onChange={(e) => setMaxTransfers(Number(e.target.value))}
            >
              <option value="0">0 (Direct only)</option>
              <option value="1">1 transfer (up to 2 legs)</option>
              <option value="2">2 transfers (up to 3 legs)</option>
            </select>
          </label>
          <label>
            Departure After (optional HH:MM)
            <input
              name="modeb_departure_after"
              value={departureAfter}
              onChange={(e) => setDepartureAfter(e.target.value)}
              placeholder="00:00"
            />
          </label>
          <label>
            Transfer Buffer Profile
            <select
              name="modeb_transfer_type"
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
        </div>

        {transferType === "custom" && (
          <div className="grid-3">
            <label>
              Min Buffer (min)
              <input
                type="number"
                min={0}
                name="modeb_custom_min"
                value={customMin}
                onChange={(e) => setCustomMin(e.target.value)}
              />
            </label>
            <label>
              Typical Buffer (min)
              <input
                type="number"
                min={0}
                name="modeb_custom_typical"
                value={customTyp}
                onChange={(e) => setCustomTyp(e.target.value)}
              />
            </label>
            <label>
              Max Buffer (min)
              <input
                type="number"
                min={0}
                name="modeb_custom_max"
                value={customMax}
                onChange={(e) => setCustomMax(e.target.value)}
              />
            </label>
          </div>
        )}

        <label>
          Alert Email (optional, used only when monitoring an eligible 2-leg trip)
          <input
            type="email"
            name="modeb_email"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            placeholder="passenger@example.com"
          />
        </label>

        {planError && (
          <div role="alert" className="banner banner-error">
            {planError}
          </div>
        )}

        <div className="actions-row">
          <button
            type="submit"
            disabled={planning || !timetableAvailable}
            className="btn-primary"
          >
            {planning ? "Finding Trains..." : "Find Routes"}
          </button>
          {!timetableAvailable && (
            <p className="muted" role="note">Unavailable until the timetable is loaded: check the backend, then use Retry above.</p>
          )}
        </div>
      </form>

      <div className="station-helper">
        <form onSubmit={handleStationSearch} className="station-search-row">
          <select
            aria-label="Apply Mode B station selection to"
            value={stationTargetField}
            onChange={(e) =>
              setStationTargetField(e.target.value as "origin" | "destination")
            }
          >
            <option value="origin">Fill Origin</option>
            <option value="destination">Fill Destination</option>
          </select>
          <input
            aria-label="Lookup Mode B station code"
            value={stationQuery}
            onChange={(e) => setStationQuery(e.target.value)}
            placeholder="Lookup station code or name (e.g., Howrah, Delhi)"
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
                  onClick={() =>
                    stationTargetField === "origin"
                      ? setOriginStation(st.station_code)
                      : setDestinationStation(st.station_code)
                  }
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

      {planning && (
        <p className="muted" aria-busy="true">
          Scanning timetable routes with RAPTOR...
        </p>
      )}

      {planResult && (
        <div className="modeb-results">
          <div className="card-header">
            <h3>
              Planned Routes: {planResult.origin_station} → {planResult.destination_station} (
              {planResult.count})
            </h3>
            <span className="muted">{planResult.message}</span>
          </div>
          <p className="muted">
            Assumptions: daily timetable without running-day masks, min transfer buffer{" "}
            {planResult.buffer_profile.min} min, max 12h layover. Ranked by earliest arrival, fewer
            transfers, buffer reliability, then risk tie-breaker.
          </p>

          {planResult.candidates.length === 0 ? (
            <div className="banner banner-info">{planResult.message}</div>
          ) : (
            <ul className="candidate-list">
              {getOrderedCandidates(planResult.candidates).map((cand, displayIdx) => (
                <li key={cand.candidate_id} className="subcard candidate-card">
                  <div className="card-header">
                    <div>
                      <strong>
                        Rank #{displayIdx + 1} ·{" "}
                        {cand.transfer_count === 0
                          ? "Direct"
                          : `${cand.transfer_count} transfer${cand.transfer_count > 1 ? "s" : ""}`}
                      </strong>{" "}
                      <span className="muted">
                        ({formatIst(cand.departure_time)} → {formatIst(cand.arrival_time)} ·{" "}
                        {formatDuration(cand.total_duration_min)})
                      </span>
                    </div>
                    <div className="badge-row">
                      <span className="tag">Buffer: {cand.buffer_reliability}</span>
                      {renderJourneyRiskBadge(cand)}
                    </div>
                  </div>

                  <div className="candidate-legs">
                    {cand.legs.map((leg, i) => (
                      <div key={`${leg.series_key}-${i}`} className="candidate-leg-row">
                        <strong>
                          Leg {i + 1}: {leg.train_number} {leg.train_name}
                        </strong>{" "}
                        — {leg.origin_station} ({formatIst(leg.scheduled_departure)}) →{" "}
                        {leg.destination_station} ({formatIst(leg.scheduled_arrival)}) [
                        {formatDuration(leg.duration_min)}]
                      </div>
                    ))}
                  </div>

                  {cand.transfers.length > 0 && (
                    <div className="candidate-transfers">
                      {cand.transfers.map((xfer, idx) => {
                        const riskEntry = transferRisks[xfer.transfer_id];
                        const assessment = riskEntry?.assessment ?? null;
                        const probsMissing =
                          assessment !== null &&
                          assessment.p_miss_typ === null &&
                          assessment.p_miss_pess === null;

                        return (
                          <div key={xfer.transfer_id} className="candidate-xfer-box">
                            <div className="card-header">
                              <strong>
                                Transfer {idx + 1} at {xfer.station_name} ({xfer.station_code})
                              </strong>
                              <span>
                                Wait: <strong>{xfer.transfer_duration_min} min</strong> (+
                                {xfer.slack_above_min_min} min above min)
                              </span>
                            </div>

                            {riskEntry?.loading && (
                              <p className="muted">Evaluating transfer risk via /api/risk...</p>
                            )}
                            {riskEntry?.error && (
                              <p className="muted">Risk unavailable: {riskEntry.error}</p>
                            )}
                            {assessment && (
                              <div>
                                <p>
                                  Transfer Risk:{" "}
                                  <span
                                    className={`badge badge-risk-${assessment.risk_label.toLowerCase()}`}
                                  >
                                    {assessment.risk_label}
                                  </span>{" "}
                                  {probsMissing ? (
                                    <span>
                                      — Miss probabilities unavailable (Slack typ/pess:{" "}
                                      <strong>
                                        {assessment.slack_typ_min ?? "N/A"} min /{" "}
                                        {assessment.slack_pess_min ?? "N/A"} min
                                      </strong>
                                      )
                                    </span>
                                  ) : (
                                    <span>
                                      — P(miss) typ/pess:{" "}
                                      <strong>
                                        {assessment.p_miss_typ !== null
                                          ? `${Math.round(assessment.p_miss_typ * 100)}%`
                                          : "Unavailable"}{" "}
                                        /{" "}
                                        {assessment.p_miss_pess !== null
                                          ? `${Math.round(assessment.p_miss_pess * 100)}%`
                                          : "Unavailable"}
                                      </strong>{" "}
                                      (N = {assessment.sample_count_n ?? "N/A"})
                                    </span>
                                  )}
                                </p>
                                {assessment.confidence && (
                                  <p className="muted">
                                    Confidence ({assessment.confidence.label}):{" "}
                                    {assessment.confidence.text}
                                  </p>
                                )}
                              </div>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  )}

                  <div className="actions-row candidate-actions">
                    {cand.monitoring_eligible && cand.handoff_payload ? (
                      <button
                        type="button"
                        className="btn-primary"
                        disabled={submittingTrip}
                        onClick={() => handleSelectCandidate(cand)}
                      >
                        {submittingTrip ? "Creating Trip..." : "Monitor This Two-Leg Trip"}
                      </button>
                    ) : (
                      <div className="muted">
                        <span className="badge badge-neutral">
                          Not eligible for 2-leg monitoring
                        </span>{" "}
                        {cand.monitoring_reason}
                      </div>
                    )}
                  </div>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </section>
  );
};
