import React from "react";
import type { TripResponse } from "../types";
import { hhmm } from "./AppViews";
import { SignRoute } from "./Signs";

/** Route line drawn only from the trip returned by the API: stations, scheduled times, reported delay. */
export const RouteLine: React.FC<{ trip: TripResponse }> = ({ trip }) => {
  const { leg_a, leg_b, transfer } = trip.itinerary;
  const status = trip.latest_status;
  const delay = status?.delay_min ?? 0;
  const label = trip.risk_status === "available" ? trip.risk_assessment?.risk_label : undefined;
  const atRisk = label === "ORANGE" || label === "RED";
  const age = trip.data_age_min;
  return (
    <div className="route" aria-label="Route line">
      <SignRoute
        from={{ code: leg_a.origin_station, name: leg_a.origin_name }}
        via={{ code: transfer.station_code, name: transfer.station_name }}
        to={{ code: leg_b.destination_station, name: leg_b.destination_name }}
        progress={status ? 1 : 0}
        delayed={atRisk}
        showTrain={Boolean(status)}
      />
      <div className="tt">
        <span>dep {hhmm(leg_a.scheduled_departure)}</span>
        <span>
          arr {transfer.station_code} {hhmm(leg_a.scheduled_arrival)}
          {delay > 0 && <b className="late-txt"> +{delay} min</b>}
        </span>
        <span>arr {hhmm(leg_b.scheduled_arrival)}</span>
      </div>
      {status ? (
        <div className="tt">
          <span>
            Last reported: <b>{status.last_station}</b>
            {age !== null && age !== undefined ? ` \u00B7 ${age} min ago` : ""}
          </span>
          <span>Reported delay: {delay} min</span>
        </div>
      ) : (
        <div className="tt">
          <span>No live report yet. Only the timetable is shown.</span>
        </div>
      )}
    </div>
  );
};
