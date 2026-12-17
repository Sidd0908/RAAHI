import React from "react";
import type { TripResponse } from "../types";

interface AlertHistoryPanelProps {
  trip: TripResponse;
}

export const AlertHistoryPanel: React.FC<AlertHistoryPanelProps> = ({ trip }) => {
  return (
    <section className="card" aria-label="Alert History">
      <div className="card-header">
        <h2>Alert History</h2>
        <span className="tag">Person 1 Alert Integration</span>
      </div>
      {trip.alerts.length > 0 ? (
        <ul className="services-list">
          {trip.alerts.map((a, idx) => (
            <li key={`${a.sent_at}-${idx}`}>
              <strong>{a.level}</strong> — {a.sent_at}: {a.message}
            </li>
          ))}
        </ul>
      ) : (
        <p className="muted">
          No alerts recorded yet. In local Person 2 mode, DynamoDB/SNS alert delivery (Person 1)
          is not active and alerts are never fabricated.
        </p>
      )}
    </section>
  );
};
