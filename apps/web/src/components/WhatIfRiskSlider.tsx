import React, { useEffect, useRef, useState } from "react";
import { ApiError, evaluateWhatIfRisk, getRiskApiBaseUrl } from "../api";
import type { RiskApiRequest, RiskApiResponse, RiskAssessment, TripResponse } from "../types";

interface WhatIfRiskSliderProps {
  trip: TripResponse;
  isOffline?: boolean;
}

const SLIDER_DEBOUNCE_MS = 300;
const PRESET_TYPES = new Set(["same_platform", "different_platform", "big_junction"]);

function formatProb(val: number | null): string {
  return val !== null ? `${Math.round(val * 100)}%` : "Unavailable";
}

function buildRiskRequest(trip: TripResponse, delayMin: number): RiskApiRequest {
  const { transfer, leg_a } = trip.itinerary;
  const transferPayload: RiskApiRequest["transfer"] = {
    transfer_id: transfer.transfer_id,
    station_code: transfer.station_code,
    arriving_train: transfer.arriving_train,
    departing_train: transfer.departing_train,
    scheduled_arrival: transfer.scheduled_arrival,
    scheduled_departure: transfer.scheduled_departure,
  };

  if (PRESET_TYPES.has(transfer.transfer_type)) {
    transferPayload.transfer_type = transfer.transfer_type;
  }
  if (
    transfer.buffer_profile &&
    transfer.buffer_profile.min >= 0 &&
    transfer.buffer_profile.max <= 180
  ) {
    transferPayload.buffer_profile = transfer.buffer_profile;
  }

  const st = trip.latest_status;
  const statusPayload: RiskApiRequest["status"] = st
    ? {
        delay_min: st.delay_min,
        last_station: st.last_station,
        reported_at: st.reported_at,
        source: st.source,
        travel_date: leg_a.origin_travel_date,
      }
    : null;

  return {
    transfer: transferPayload,
    status: statusPayload,
    now: trip.evaluated_at,
    what_if_delay_min: delayMin,
  };
}

function renderAssessmentSummary(
  assessment: RiskAssessment,
  options: { heading: string; emptyProbLabel?: string; isHypothetical?: boolean },
) {
  const showSim = Boolean(
    options.isHypothetical && (assessment.is_simulated || assessment.scenario_applied),
  );
  const probsMissing =
    assessment.p_miss_typ === null && assessment.p_miss_pess === null;

  return (
    <div className="subcard">
      <div className="card-header">
        <h3>{options.heading}</h3>
        <div className="badge-row">
          {showSim && <span className="badge badge-sim">[SIMULATED]</span>}
          <span className={`badge badge-risk-${assessment.risk_label.toLowerCase()}`}>
            {assessment.risk_label}
          </span>
        </div>
      </div>

      {showSim && (
        <p className="hint">
          Hypothetical scenario result — not a live train observation.
        </p>
      )}

      <p>
        Staleness: <strong>{assessment.staleness_state}</strong>
        {assessment.data_age_min !== null
          ? ` (${assessment.data_age_min} min old)`
          : " (no status report yet)"}
      </p>

      {probsMissing ? (
        <p>
          <strong>Miss probabilities unavailable for this route</strong> — showing schedule slack
          only (typ / pess):{" "}
          <strong>
            {assessment.slack_typ_min ?? "N/A"} min / {assessment.slack_pess_min ?? "N/A"} min
          </strong>
        </p>
      ) : (
        <>
          <p>
            P(miss) typical / pessimistic:{" "}
            <strong>
              {formatProb(assessment.p_miss_typ)} / {formatProb(assessment.p_miss_pess)}
            </strong>{" "}
            {assessment.sample_count_n !== null ? `(N = ${assessment.sample_count_n})` : ""}
          </p>
          <p>
            Slack typical / pessimistic:{" "}
            <strong>
              {assessment.slack_typ_min ?? "N/A"} min / {assessment.slack_pess_min ?? "N/A"} min
            </strong>
          </p>
        </>
      )}

      {assessment.confidence &&
        (assessment.confidence.label || assessment.confidence.text) && (
          <p className="muted">
            Confidence: <strong>{assessment.confidence.label}</strong>
            {assessment.confidence.text ? ` — ${assessment.confidence.text}` : ""}
          </p>
        )}

      {assessment.reasons && assessment.reasons.length > 0 && (
        <ul className="reasons-list">
          {assessment.reasons.map((r, i) => (
            <li key={i}>{r}</li>
          ))}
        </ul>
      )}
    </div>
  );
}

export const WhatIfRiskSlider: React.FC<WhatIfRiskSliderProps> = ({
  trip,
  isOffline = false,
}) => {
  const [whatIfDelayMin, setWhatIfDelayMin] = useState(0);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<RiskApiResponse | null>(null);

  const reqSeqRef = useRef(0);
  const timerRef = useRef<number | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  const tripEvalSignature = `${trip.trip_id}|${trip.evaluated_at}|${trip.latest_status?.reported_at ?? "none"}|${trip.latest_status?.delay_min ?? 0}`;

  useEffect(() => {
    setWhatIfDelayMin(0);
    setResult(null);
    setError(null);
    setLoading(false);
    reqSeqRef.current += 1;
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
      timerRef.current = null;
    }
    if (abortRef.current) {
      abortRef.current.abort();
      abortRef.current = null;
    }
  }, [tripEvalSignature]);

  useEffect(() => {
    return () => {
      if (timerRef.current !== null) {
        window.clearTimeout(timerRef.current);
      }
      if (abortRef.current) {
        abortRef.current.abort();
      }
    };
  }, []);

  async function executeRiskRequest(delayMin: number) {
    const seq = ++reqSeqRef.current;
    if (abortRef.current) {
      abortRef.current.abort();
    }
    const controller = new AbortController();
    abortRef.current = controller;
    setLoading(true);
    setError(null);

    try {
      const payload = buildRiskRequest(trip, delayMin);
      const res = await evaluateWhatIfRisk(payload, { signal: controller.signal });
      if (seq !== reqSeqRef.current) return;
      setResult(res);
    } catch (err: unknown) {
      if (seq !== reqSeqRef.current) return;
      if (err instanceof Error && err.name === "AbortError") {
        return;
      }
      if (err instanceof ApiError) {
        if (err.code === "ARTIFACTS_UNAVAILABLE") {
          setError(
            "Risk service unavailable (ARTIFACTS_UNAVAILABLE): historical delay distributions are not loaded on the server.",
          );
        } else {
          setError(`${err.code}: ${err.message}`);
        }
      } else {
        setError(
          err instanceof Error ? err.message : "Failed to calculate what-if risk.",
        );
      }
    } finally {
      if (seq === reqSeqRef.current) {
        setLoading(false);
      }
    }
  }

  function handleSliderChange(nextValue: number) {
    const clamped = Math.max(0, Math.min(720, Math.round(nextValue)));
    setWhatIfDelayMin(clamped);
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
    }
    timerRef.current = window.setTimeout(() => {
      timerRef.current = null;
      void executeRiskRequest(clamped);
    }, SLIDER_DEBOUNCE_MS);
  }

  const origAssessment =
    trip.evaluation_error || trip.risk_status !== "available"
      ? null
      : trip.risk_assessment;

  return (
    <section className="card sim-zone whatif-zone" aria-label="What-If Delay Risk Slider">
      <div className="card-header">
        <div>
          <h2>What-If Delay Explorer</h2>
          <p className="muted">
            Stateless scenario check via <code>POST {getRiskApiBaseUrl()}/api/risk</code> — never
            persisted or sent as an alert.
          </p>
        </div>
        <div className="badge-row">
          {whatIfDelayMin > 0 && <span className="badge badge-sim">[SIMULATED] SCENARIO</span>}
          <span className="tag">Additional Delay: +{whatIfDelayMin} min</span>
        </div>
      </div>

      {isOffline && (
        <div role="status" className="banner banner-warn">
          Offline: remote what-if risk calculation via AWS cannot run until network access returns.
        </div>
      )}

      <div className="whatif-controls">
        <label htmlFor="whatif-delay-slider">
          Additional Hypothetical Delay (0 to 720 min):{" "}
          <strong>+{whatIfDelayMin} min</strong>
        </label>
        <div className="whatif-slider-row">
          <input
            id="whatif-delay-slider"
            type="range"
            min={0}
            max={720}
            step={5}
            value={whatIfDelayMin}
            onChange={(e) => handleSliderChange(Number(e.target.value))}
          />
          <button
            type="button"
            className="btn-secondary"
            disabled={loading}
            onClick={() => {
              if (timerRef.current !== null) {
                window.clearTimeout(timerRef.current);
                timerRef.current = null;
              }
              void executeRiskRequest(whatIfDelayMin);
            }}
          >
            {loading ? "Calculating..." : "Evaluate Scenario"}
          </button>
        </div>
      </div>

      {loading && (
        <p className="muted" aria-busy="true">
          Calculating hypothetical risk for +{whatIfDelayMin} min additional delay...
        </p>
      )}

      {error && (
        <div role="status" className="banner banner-error">
          <strong>What-if risk unavailable:</strong> {error}
        </div>
      )}

      <div className="grid-2">
        {origAssessment ? (
          renderAssessmentSummary(origAssessment, {
            heading: "Original Risk Assessment",
            isHypothetical: Boolean(origAssessment.is_simulated),
          })
        ) : (
          <div className="subcard">
            <h3>Original Risk Assessment</h3>
            <p className="muted">
              {trip.evaluation_error
                ? "Baseline evaluation could not be loaded (see Connection Risk panel above)."
                : "Baseline risk assessment has not been computed yet — adjust the slider to evaluate a scenario."}
            </p>
          </div>
        )}

        {result ? (
          renderAssessmentSummary(result.risk, {
            heading: `Hypothetical Risk Assessment (+${result.inputs.what_if_delay_min} min)`,
            isHypothetical: result.inputs.what_if_delay_min > 0 || result.risk.is_simulated,
          })
        ) : (
          <div className="subcard">
            <h3>Hypothetical Risk Assessment</h3>
            <p className="muted">
              Move the slider (0–720 min) or click &quot;Evaluate Scenario&quot; to preview how
              additional delay changes connection risk.
            </p>
          </div>
        )}
      </div>
    </section>
  );
};
