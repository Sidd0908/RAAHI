import React from "react";
import type { TripResponse } from "../types";

interface JourneyDashboardProps {
  trip: TripResponse;
  refreshing?: boolean;
  onRefresh?: () => Promise<void>;
}

function formatIst(iso: string | null): string {
  if (!iso) return "Unavailable";
  const match = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})/.exec(iso);
  if (match) {
    return `${match[1]} ${match[2]} IST`;
  }
  return iso;
}

export const JourneyDashboard: React.FC<JourneyDashboardProps> = ({
  trip,
  refreshing = false,
  onRefresh,
}) => {
  const { leg_a, leg_b, transfer } = trip.itinerary;
  const status = trip.latest_status;
  const isSimulated = Boolean(
    status?.source === "simulated" || trip.risk_assessment?.is_simulated,
  );
  const ageMin = trip.data_age_min;
  const isStale = Boolean(
    (ageMin !== null && ageMin > 30) ||
      trip.risk_assessment?.staleness_state === "stale" ||
      trip.risk_assessment?.staleness_state === "silent",
  );

  return (
    <section className="card" aria-label="Journey Dashboard">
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
          {isStale && <span className="badge badge-stale">STALE FEED ({ageMin ?? "?"} min old)</span>}
          {trip.risk_assessment && (
            <span className={`badge badge-risk-${trip.risk_assessment.risk_label.toLowerCase()}`}>
              Risk: {trip.risk_assessment.risk_label}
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

      <div className="grid-2">
        <div className="subcard">
          <h3>Leg 1 — Train {leg_a.train_number} ({leg_a.train_name})</h3>
          <p>
            <strong>{leg_a.origin_station}</strong> ({leg_a.origin_name}) →{" "}
            <strong>{leg_a.destination_station}</strong> ({leg_a.destination_name})
          </p>
          <p>Scheduled Departure: {formatIst(leg_a.scheduled_departure)}</p>
          <p>Scheduled Arrival at {transfer.station_code}: {formatIst(leg_a.scheduled_arrival)}</p>
          <p>Expected Arrival (with latest delay): {formatIst(trip.expected_arrival)}</p>
        </div>

        <div className="subcard">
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
        <div className="subcard">
          <h3>Live / Simulated Status &amp; Data Age</h3>
          {status ? (
            <>
              <p>
                Delay: <strong>{status.delay_min} min</strong> at{" "}
                <strong>{status.last_station}</strong>
              </p>
              <p>Reported at: {formatIst(status.reported_at)}</p>
              <p>
                Data Age: <strong>{ageMin !== null ? `${ageMin} min` : "Unknown"}</strong> | Source:{" "}
                <strong>{status.source}</strong>
              </p>
            </>
          ) : (
            <p className="muted">
              No status events reported yet for {leg_a.series_key}. Use the simulator panel below to emit updates.
            </p>
          )}
        </div>

        <div className="subcard">
          <h3>Connection Risk (Person 1 Intelligence)</h3>
          {trip.risk_status === "available" && trip.risk_assessment ? (
            <>
              <p>
                Risk Level: <strong>{trip.risk_assessment.risk_label}</strong> | Staleness:{" "}
                <strong>{trip.risk_assessment.staleness_state}</strong>
              </p>
              <p>
                P(miss) typical / pessimistic:{" "}
                <strong>
                  {trip.risk_assessment.p_miss_typ !== null
                    ? `${Math.round(trip.risk_assessment.p_miss_typ * 100)}%`
                    : "Unavailable"}{" "}
                  /{" "}
                  {trip.risk_assessment.p_miss_pess !== null
                    ? `${Math.round(trip.risk_assessment.p_miss_pess * 100)}%`
                    : "Unavailable"}
                </strong>{" "}
                (N = {trip.risk_assessment.sample_count_n ?? "N/A"})
              </p>
              <ul className="reasons-list">
                {trip.risk_assessment.reasons.map((reason, idx) => (
                  <li key={idx}>{reason}</li>
                ))}
              </ul>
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
        <div className="subcard">
          <h3>Next Two Feasible Services from {transfer.station_code}</h3>
          {trip.next_services.length > 0 ? (
            <ul className="services-list">
              {trip.next_services.map((svc) => (
                <li key={`${svc.train_number}-${svc.departure}`}>
                  <strong>
                    {svc.train_number} {svc.train_name}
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

        <div className="subcard">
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
