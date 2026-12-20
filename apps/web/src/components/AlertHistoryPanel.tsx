import React from "react";
import type { AlertRecord, TripResponse } from "../types";

interface AlertHistoryPanelProps {
  trip: TripResponse;
  alerts?: AlertRecord[];
  loading?: boolean;
  error?: string | null;
  source?: string | null;
  integrationStatus?: string | null;
  message?: string | null;
  isOffline?: boolean;
  /** Set when a view filter hides alerts that exist; swaps the empty-state wording. */
  filteredOutCount?: number;
  onRefreshAlerts?: () => Promise<void>;
}

function formatAlertPrefix(alert: AlertRecord): string {
  if (!alert.is_simulated) return "";
  const title = (alert.subject || alert.message || "").trimStart();
  return title.startsWith("[SIMULATED]") ? "" : "[SIMULATED] ";
}

function sortNewestFirst(alerts: AlertRecord[]): AlertRecord[] {
  return [...alerts]
    .sort((a, b) => String(b.sent_at || "").localeCompare(String(a.sent_at || "")))
    .slice(0, 50);
}

export const AlertHistoryPanel: React.FC<AlertHistoryPanelProps> = ({
  trip,
  alerts,
  loading = false,
  error = null,
  source = null,
  integrationStatus = null,
  message = null,
  isOffline = false,
  filteredOutCount = 0,
  onRefreshAlerts,
}) => {
  const effectiveAlerts = sortNewestFirst(alerts ?? trip.alerts ?? []);

  return (
    <section className="card" aria-label="Alert History">
      <div className="card-header">
        <div>
          <h2>Alert History</h2>
          {source && (
            <p className="muted">
              Source: <code>{source}</code> (showing up to 50 newest alerts)
            </p>
          )}
        </div>
        <div className="badge-row">
          <span className="tag">Person 1 Alert Integration</span>
          {onRefreshAlerts && (
            <button
              type="button"
              className="btn-secondary"
              disabled={loading}
              onClick={() => void onRefreshAlerts()}
            >
              {loading ? "Loading Alerts..." : "Refresh Alerts"}
            </button>
          )}
        </div>
      </div>

      {loading && effectiveAlerts.length === 0 && (
        <p className="muted" aria-busy="true">
          Loading alert history...
        </p>
      )}

      {isOffline && !error && (
        <div role="status" className="banner banner-warn">
          Offline: live alert history cannot be refreshed until network connectivity returns.
        </div>
      )}

      {error && (
        <div className="banner banner-error" aria-live="polite">
          Alert history unavailable: {error}
        </div>
      )}

      {effectiveAlerts.length > 0 ? (
        <ul className="services-list timeline">
          {effectiveAlerts.map((a, idx) => {
            const simPrefix = formatAlertPrefix(a);
            const heading = a.subject
              ? `${simPrefix}${a.subject}`
              : `${simPrefix}${a.level}${a.kind ? ` (${a.kind})` : ""}`;
            return (
              <li key={`${a.sent_at}-${a.dedupe_key ?? idx}`} className={`tl-item tl-${String(a.level).toLowerCase()}`}>
                <div>
                  <strong>{heading}</strong>
                  {a.delivery_status && (
                    <span className="muted"> — {a.delivery_status}</span>
                  )}
                  <span className="muted"> | {a.sent_at}</span>
                </div>
                <div>{a.message}</div>
                {a.reason && <div className="muted">Reason: {a.reason}</div>}
                {(a.p_miss_typ !== undefined || a.p_miss_pess !== undefined) && (
                  <div className="muted">
                    P(miss): {a.p_miss_typ !== undefined ? `${Math.round(a.p_miss_typ * 100)}%` : "?"}{" "}
                    typical /{" "}
                    {a.p_miss_pess !== undefined ? `${Math.round(a.p_miss_pess * 100)}%` : "?"}{" "}
                    pessimistic
                    {a.decision_deadline ? ` | Decision deadline: ${a.decision_deadline}` : ""}
                  </div>
                )}
                {a.next_services && a.next_services.length > 0 && (
                  <div className="muted">
                    Recovery options:{" "}
                    {a.next_services
                      .map((svc) =>
                        svc.same_times_as && svc.same_times_as.length > 0
                          ? `${svc.train_number} (or ${svc.same_times_as.join(", ")}) at ${svc.departure}`
                          : `${svc.train_number} at ${svc.departure}`,
                      )
                      .join("; ")}
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      ) : (
        !loading &&
        !error && (
          <p className="muted">
            {filteredOutCount > 0
              ? "No alerts match this filter. Choose All to see every alert."
              : integrationStatus === "unavailable" && message
                ? message
                : "No alerts recorded yet for this trip. Alerts appear here once evaluated by Person 1's AWS loop; alerts are never fabricated."}
          </p>
        )
      )}
    </section>
  );
};
