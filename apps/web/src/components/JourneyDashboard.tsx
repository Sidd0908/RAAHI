import React from "react";
import type { TripResponse } from "../types";
import { formatIst } from "../utils/format";
import { RiskDial } from "./RiskDial";
import { RouteLine } from "./RouteLine";

interface JourneyDashboardProps {
  trip: TripResponse;
  refreshing?: boolean;
  onRefresh?: () => Promise<void>;
}

export const JourneyDashboard: React.FC<JourneyDashboardProps> = ({
  trip,
  refreshing = false,
  onRefresh,
}) => {
  const { leg_a, leg_b, transfer } = trip.itinerary;
  const status = trip.latest_status;
  const evalError = trip.evaluation_error ?? trip.evaluation_meta?.evaluation_error ?? null;
  const riskAssessment = evalError ? null : trip.risk_assessment;
  const isSimulated = Boolean(
    status?.source === "simulated" || riskAssessment?.is_simulated || trip.latest_decision?.is_simulated,
  );
  const ageMin = trip.data_age_min;
  const hasUpdates = status !== null;
  const isStale = Boolean(
    hasUpdates &&
      ((ageMin !== null && ageMin > 30) ||
        riskAssessment?.staleness_state === "stale" ||
        riskAssessment?.staleness_state === "silent"),
  );
  const isLive = Boolean(status?.source === "live" && !isSimulated);

  return (
    <section className="card dash" aria-label="Journey Dashboard">
      <div className="card-header">
        <div>
          <h2>
            Journey {leg_a.origin_station} → {transfer.station_code} → {leg_b.destination_station}
          </h2>
          <p className="muted">
            Trip ID: {trip.trip_id} | Evaluated at: {formatIst(trip.evaluated_at)}
          </p>
        </div>
        <div className="badge-row">
          {isSimulated && <span className="badge badge-sim">SIMULATED DATA</span>}
          {isLive && <span className="badge badge-live">LIVE FEED</span>}
          {!hasUpdates && <span className="badge badge-neutral">No updates yet</span>}
          {isStale && <span className="badge badge-stale">STALE FEED ({ageMin ?? "?"} min old)</span>}
          {riskAssessment && (
            <span className={`badge badge-risk-${riskAssessment.risk_label.toLowerCase()}`}>
              Risk: {riskAssessment.risk_label}
            </span>
          )}
          {onRefresh && (
            <button
              type="button"
              className="btn-secondary"
              disabled={refreshing}
              onClick={() => void onRefresh()}
            >
              {refreshing ? "Refreshing..." : "Refresh Trip"}
            </button>
          )}
        </div>
      </div>

      {trip.timetable_warnings && trip.timetable_warnings.length > 0 && (
        <div role="status" className="banner banner-warn">
          <strong>Timetable Warning:</strong> {trip.timetable_warnings.join(" ")}
        </div>
      )}

      <div className="subcard route-card">
        <h3>Journey timeline</h3>
        <RouteLine trip={trip} />
      </div>

      <div className="grid-2">
        <div className="subcard sub-leg1">
          <h3>Leg 1 — Train {leg_a.train_number} ({leg_a.train_name})</h3>
          <p>
            <strong>{leg_a.origin_station}</strong> ({leg_a.origin_name}) →{" "}
            <strong>{leg_a.destination_station}</strong> ({leg_a.destination_name})
          </p>
          <p>Scheduled Departure: {formatIst(leg_a.scheduled_departure)}</p>
          <p>Scheduled Arrival at {transfer.station_code}: {formatIst(leg_a.scheduled_arrival)}</p>
          <p>Expected Arrival (with latest delay): {formatIst(trip.expected_arrival)}</p>
        </div>

        <div className="subcard sub-leg2">
          <h3>Leg 2 — Train {leg_b.train_number} ({leg_b.train_name})</h3>
          <p>
            <strong>{leg_b.origin_station}</strong> ({leg_b.origin_name}) →{" "}
            <strong>{leg_b.destination_station}</strong> ({leg_b.destination_name})
          </p>
          <p>Scheduled Departure from {transfer.station_code}: {formatIst(leg_b.scheduled_departure)}</p>
          <p>Scheduled Arrival: {formatIst(leg_b.scheduled_arrival)}</p>
          <p>
            Transfer Gap: <strong>{transfer.transfer_duration_min} min</strong> | Buffer (min/typ/max):{" "}
            {transfer.buffer_profile.min} / {transfer.buffer_profile.typical} / {transfer.buffer_profile.max} min
          </p>
        </div>
      </div>

      <div className="grid-2">
        <div className="subcard sub-status">
          <h3>Live / Simulated Status &amp; Data Age</h3>
          {status ? (
            <>
              <p>
                {status.delay_min > 0 ? (
                  <>
                    Reported delay: <strong>{status.delay_min} min</strong> at{" "}
                    <strong>{status.last_station}</strong>
                  </>
                ) : (
                  <>
                    On time (0 min delay) reported at{" "}
                    <strong>{status.last_station}</strong>
                  </>
                )}
              </p>
              <p>Reported at: {formatIst(status.reported_at)}</p>
              <p>
                Data Age: <strong>{ageMin !== null ? `${ageMin} min` : "Unknown"}</strong> | Source:{" "}
                <strong>{status.source === "simulated" ? "Simulated" : status.source === "live" ? "Live" : status.source}</strong>
              </p>
            </>
          ) : (
            <p className="muted">
              <strong>No updates yet</strong> for {leg_a.series_key}. Live position has not
              reported yet; use the simulator panel below to test updates.
            </p>
          )}
        </div>

        <div className="subcard sub-risk">
          <h3>Connection Risk (Person 1 Intelligence)</h3>
          {evalError || trip.risk_status === "error" ? (
            <div className="banner banner-error">
              <strong>Evaluator Error:</strong> {evalError ?? trip.risk_unavailable_reason ?? "Evaluation failed."}
            </div>
          ) : trip.risk_status === "available" && riskAssessment ? (
            <>
              <p>
                Risk Level: <strong>{riskAssessment.risk_label}</strong> | Staleness:{" "}
                <strong>{riskAssessment.staleness_state}</strong>
                {riskAssessment.is_simulated && <span> (SIMULATED)</span>}
              </p>
              {riskAssessment.p_miss_typ === null && riskAssessment.p_miss_pess === null ? (
                <p>
                  <strong>Miss probabilities unavailable for this route</strong> — schedule slack
                  (typ / pess):{" "}
                  <strong>
                    {riskAssessment.slack_typ_min ?? "N/A"} min /{" "}
                    {riskAssessment.slack_pess_min ?? "N/A"} min
                  </strong>
                </p>
              ) : (
                <>
                  <p>
                    P(miss) typical / pessimistic:{" "}
                    <strong>
                      {riskAssessment.p_miss_typ !== null
                        ? `${Math.round(riskAssessment.p_miss_typ * 100)}%`
                        : "Unavailable"}{" "}
                      /{" "}
                      {riskAssessment.p_miss_pess !== null
                        ? `${Math.round(riskAssessment.p_miss_pess * 100)}%`
                        : "Unavailable"}
                    </strong>{" "}
                    (N = {riskAssessment.sample_count_n ?? "N/A"})
                  </p>
                  <p>
                    Slack typical / pessimistic:{" "}
                    <strong>
                      {riskAssessment.slack_typ_min ?? "N/A"} min /{" "}
                      {riskAssessment.slack_pess_min ?? "N/A"} min
                    </strong>
                  </p>
                </>
              )}
              {riskAssessment.p_miss_pess !== null && (
                <RiskDial
                  probability={riskAssessment.p_miss_pess}
                  label={riskAssessment.risk_label}
                  caption="Bad-day miss chance"
                />
              )}
              {riskAssessment.p_miss_typ !== null && riskAssessment.p_miss_pess !== null && (
                <div className="meters" aria-hidden="true">
                  <div className="meter-tile">
                    <div className="k">Most likely</div>
                    <div className="meter-num">{Math.round(riskAssessment.p_miss_typ * 100)}%</div>
                    <div className="meter"><i style={{ width: `${Math.max(1.5, riskAssessment.p_miss_typ * 100)}%`, background: "var(--teal2)" }} /></div>
                    <small>normal platform change</small>
                  </div>
                  <div className="meter-tile">
                    <div className="k">If things go badly</div>
                    <div className={`meter-num c-${riskAssessment.risk_label.toLowerCase()}`}>{Math.round(riskAssessment.p_miss_pess * 100)}%</div>
                    <div className="meter"><i className={`bg-${riskAssessment.risk_label.toLowerCase()}`} style={{ width: `${Math.max(1.5, riskAssessment.p_miss_pess * 100)}%` }} /></div>
                    <small>slow change, older data</small>
                  </div>
                </div>
              )}
              <ul className="reasons-list">
                {riskAssessment.reasons.map((reason, idx) => (
                  <li key={idx}>{reason}</li>
                ))}
              </ul>
              {riskAssessment.confidence &&
                (riskAssessment.confidence.label || riskAssessment.confidence.text) && (
                  <p className="muted" data-testid="risk-confidence">
                    Confidence: <strong>{riskAssessment.confidence.label}</strong>
                    {riskAssessment.confidence.text ? ` — ${riskAssessment.confidence.text}` : ""}
                  </p>
                )}
              {trip.latest_decision && (
                <p className="muted">
                  Alert Decision: <strong>{trip.latest_decision.level}</strong>
                  {trip.latest_decision.kind ? ` (${trip.latest_decision.kind})` : ""} —{" "}
                  {trip.latest_decision.reason}
                </p>
              )}
            </>
          ) : (
            <div className="banner banner-info">
              {trip.risk_unavailable_reason ??
                "Risk assessment is unavailable (Person 1 compiled distributions not loaded)."}
            </div>
          )}
        </div>
      </div>

      <div className="grid-2">
        <div className="subcard sub-services">
          <h3>Next Two Feasible Services from {transfer.station_code}</h3>
          {trip.next_services.length > 0 ? (
            <ul className="services-list">
              {trip.next_services.map((svc) => (
                <li key={`${svc.train_number}-${svc.departure}`}>
                  <strong>
                    {svc.train_number} {svc.train_name}
                    {svc.same_times_as && svc.same_times_as.length > 0 && (
                      <span> (or {svc.same_times_as.join(", ")})</span>
                    )}
                  </strong>
                  <div>
                    Departs {svc.departure_station}: {formatIst(svc.departure)} → Arrives{" "}
                    {svc.arrival_station}: {formatIst(svc.arrival)} ({svc.wait_min} min wait)
                  </div>
                </li>
              ))}
            </ul>
          ) : (
            <p className="muted">{trip.next_services_message}</p>
          )}
        </div>

        <div className="subcard sub-deadline">
          <h3>Decision Deadline</h3>
          {trip.decision_deadline ? (
            <>
              <p className="deadline-value">{formatIst(trip.decision_deadline)}</p>
              <p className="muted">{trip.decision_deadline_assumption}</p>
            </>
          ) : (
            <p className="muted">{trip.decision_deadline_assumption}</p>
          )}
        </div>
      </div>
    </section>
  );
};
