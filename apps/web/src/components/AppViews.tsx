import { LogoMark } from "./Logo";
import React from "react";
import type { AlertRecord, RiskLabel, TripResponse } from "../types";
import { formatIst } from "../utils/format";
import type { MotionSettings } from "../utils/motion";
import { SignRoute } from "./Signs";

export type ViewId = "home" | "add" | "trip" | "alerts" | "backups" | "how" | "settings";

/* ---------- small helpers ---------- */
export function hhmm(iso: string | null | undefined): string {
  if (!iso) return "--:--";
  const m = /T(\d{2}:\d{2})/.exec(iso);
  return m ? m[1] : iso;
}

function dayLabel(iso: string): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso);
  if (!m) return iso;
  const d = new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3])));
  return d.toLocaleDateString("en-GB", { weekday: "short", day: "numeric", month: "short", timeZone: "UTC" });
}

export interface TripHeadline {
  level: RiskLabel | "NONE";
  headline: string;
  sub: string;
  lost: boolean;
}

export function tripHeadline(trip: TripResponse): TripHeadline {
  const r = trip.risk_assessment;
  const { leg_a, leg_b, transfer } = trip.itinerary;
  const delay = trip.latest_status?.delay_min ?? 0;
  const late = delay > 0 ? `${leg_a.train_name} is running about ${delay} min late.` : `${leg_a.train_name} is on time.`;
  if (!r || trip.risk_status !== "available") {
    return {
      level: "NONE",
      headline: "Waiting for the first update",
      sub: "We have no risk reading yet. It appears here once your train reports or you run the simulator.",
      lost: false,
    };
  }
  if (!trip.latest_status && (r.staleness_state === "silent" || r.staleness_state === "stale")) {
    return {
      level: r.risk_label,
      headline: "No live updates yet",
      sub: "Showing timetable-based risk. It will sharpen once your train reports a delay.",
      lost: false,
    };
  }
  if (r.staleness_state === "silent" || r.staleness_state === "stale") {
    return {
      level: r.risk_label,
      headline: "We have lost track of your train",
      sub: "No recent update. Your connection may be at more risk than shown.",
      lost: true,
    };
  }
  switch (r.risk_label) {
    case "GREEN":
      return { level: "GREEN", headline: "Your connection looks safe", sub: `${late} Nothing to do; we keep watching.`, lost: false };
    case "YELLOW":
      return { level: "YELLOW", headline: "Keep an eye on your connection", sub: `${late} Still likely fine.`, lost: false };
    case "ORANGE":
      return { level: "ORANGE", headline: `Your connection at ${transfer.station_name} is at risk`, sub: `${late} Keep a backup in mind.`, lost: false };
    default:
      return { level: "RED", headline: `You will probably miss ${leg_b.train_number}`, sub: `${late} Plan on a backup train.`, lost: false };
  }
}

const LEVEL_LABEL: Record<string, string> = { GREEN: "GREEN", YELLOW: "YELLOW", ORANGE: "ORANGE", RED: "RED", NONE: "WAITING" };

const Ico: React.FC<{ d: string }> = ({ d }) => (
  <svg viewBox="0 0 24 24" aria-hidden="true">
    <path d={d} />
  </svg>
);

/* ---------- sidebar ---------- */
const NAV: { id: ViewId; label: string; icon: string; mobile: boolean; short: string }[] = [
  { id: "home", label: "My trips", icon: "M3 11l9-8 9 8v9a1 1 0 01-1 1H4a1 1 0 01-1-1z", mobile: true, short: "Trips" },
  { id: "add", label: "Add trip", icon: "M12 3a9 9 0 100 18 9 9 0 000-18zM12 8v8M8 12h8", mobile: true, short: "Add" },
  { id: "trip", label: "Trip status", icon: "M4 17l6-6 4 4 6-8", mobile: true, short: "Status" },
  { id: "alerts", label: "Alerts", icon: "M6 8a6 6 0 0112 0c0 7 3 8 3 8H3s3-1 3-8M10 20a2 2 0 004 0", mobile: true, short: "Alerts" },
  { id: "backups", label: "Backups", icon: "M4 8h13l-3-3M20 16H7l3 3", mobile: true, short: "Backups" },
  { id: "how", label: "How it works", icon: "M12 3a9 9 0 100 18 9 9 0 000-18zM12 11v6M12 7.5v.5", mobile: true, short: "How" },
  { id: "settings", label: "Settings", icon: "M12 15a3 3 0 100-6 3 3 0 000 6zM19 12h2M3 12h2M12 3v2M12 19v2M5.6 5.6l1.4 1.4M17 17l1.4 1.4M5.6 18.4L7 17M17 7l1.4-1.4", mobile: true, short: "Settings" },
];

export const Sidebar: React.FC<{
  view: ViewId;
  onChange: (v: ViewId) => void;
  alertCount: number;
  christmas: boolean;
}> = ({ view, onChange, alertCount, christmas }) => (
  <aside className="side">
    <div className="logo">
      <LogoMark size={38} />
      <div>
        <span className="logo-name">RAAHI{christmas ? " 🎄" : ""}</span>
        <small className="logo-sub">JOURNEY INTELLIGENCE</small>
      </div>
    </div>
    <nav className="side-nav" aria-label="Main">
      {NAV.map((n) => (
        <button
          key={n.id}
          type="button"
          className={`nav-item${view === n.id ? " on" : ""}${n.mobile ? "" : " no-mobile"}`}
          aria-current={view === n.id ? "page" : undefined}
          onClick={() => onChange(n.id)}
        >
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d={n.icon} />
          </svg>
          <span className="nav-full">{n.label}</span>
          <span className="nav-short" aria-hidden="true">{n.short}</span>
          {n.id === "alerts" && alertCount > 0 && <span className="nav-badge">{alertCount}</span>}
        </button>
      ))}
    </nav>
    <div className="side-spacer" />
    <div className="side-note sidefoot">
      RAAHI is decision support only; it does not book tickets or confirm seats.
    </div>
  </aside>
);

/* ---------- shared bits ---------- */
export const PageHead: React.FC<{ title: string; sub?: React.ReactNode; right?: React.ReactNode; kicker?: string }> = ({
  title,
  sub,
  right,
  kicker,
}) => (
  <div className="page-head">
    <div>
      {kicker && <div className="k">{kicker}</div>}
      <h1>{title}</h1>
      {sub && <div className="page-sub">{sub}</div>}
    </div>
    <span className="topbar-spacer" />
    {right}
  </div>
);

const NoTrip: React.FC<{ onGo: () => void; text?: string }> = ({ onGo, text }) => (
  <section className="card empty-state">
    <h2>No trip yet</h2>
    <p className="muted">{text ?? "Add your two trains first, then this page fills in from your trip."}</p>
    <button type="button" className="btn-primary" onClick={onGo}>
      Add a trip
    </button>
  </section>
);

/* ---------- status hero (Trip status page) ---------- */
export const StatusHero: React.FC<{ trip: TripResponse }> = ({ trip }) => {
  const h = tripHeadline(trip);
  const level = h.level === "NONE" ? "none" : h.level.toLowerCase();
  return (
    <section className={`status-hero lv-${level}`} aria-label="Connection status">
      <div className={`status-dot dot-${level}`}>{LEVEL_LABEL[h.level]}</div>
      <div className="status-text">
        <h2>{h.headline}</h2>
        <p>{h.sub}</p>
      </div>
      <div className="status-decide">
        <div className="k">Decide by</div>
        <div className="decide-big">{trip.decision_deadline ? hhmm(trip.decision_deadline) : "--:--"}</div>
        <div className="decide-note">{trip.decision_deadline ? "before the first backup" : "no backup found"}</div>
      </div>
    </section>
  );
};

/* ---------- home ---------- */
export const HomeView: React.FC<{
  trip: TripResponse | null;
  alerts: AlertRecord[] | undefined;
  onGo: (v: ViewId) => void;
}> = ({ trip, alerts, onGo }) => {
  const h = trip ? tripHeadline(trip) : null;
  const level = h ? (h.level === "NONE" ? "none" : h.level.toLowerCase()) : "none";
  const recent = [...(alerts ?? trip?.alerts ?? [])]
    .sort((a, b) => String(b.sent_at).localeCompare(String(a.sent_at)))
    .slice(0, 2);
  return (
    <div>
      <p className="lede" aria-label="Welcome">
        Never miss the connection.{" "}
        {trip ? "1 trip is being watched. Live risk, backup trains and a clear decide-by time." : "Live risk, backup trains and a clear decide-by time."}
      </p>
      <div className="page-head">
        <h1 className="h-sm">My trips</h1>
        <span className="topbar-spacer" />
        <button type="button" className="btn-primary" onClick={() => onGo("add")}>
          + Add a trip
        </button>
      </div>
      <div className="main-stack">
        {trip && h ? (
          <article
            className="card pass"
            role="button"
            tabIndex={0}
            aria-label={`Open trip ${trip.itinerary.leg_a.origin_name} to ${trip.itinerary.leg_b.destination_name}`}
            onClick={() => onGo("trip")}
            onKeyDown={(e) => {
              if (e.key === "Enter" || e.key === " ") {
                e.preventDefault();
                onGo("trip");
              }
            }}
          >
            <i className="ribbon" aria-hidden="true" />
            <div className="l">
              <div className="eyebrow">Pass · 2 legs · {dayLabel(trip.itinerary.travel_date)}</div>
              <SignRoute
                from={{ code: trip.itinerary.leg_a.origin_station, name: trip.itinerary.leg_a.origin_name }}
                via={{ code: trip.itinerary.transfer.station_code, name: trip.itinerary.transfer.station_name }}
                to={{ code: trip.itinerary.leg_b.destination_station, name: trip.itinerary.leg_b.destination_name }}
                progress={trip.latest_status ? 1 : 0}
                delayed={h.level === "ORANGE" || h.level === "RED"}
              />
              <div className="meta">
                <span>
                  Leg 1<b>{trip.itinerary.leg_a.train_number} · {hhmm(trip.itinerary.leg_a.scheduled_departure)}→{hhmm(trip.itinerary.leg_a.scheduled_arrival)}</b>
                </span>
                <span>
                  Leg 2<b>{trip.itinerary.leg_b.train_number} · {hhmm(trip.itinerary.leg_b.scheduled_departure)}→{hhmm(trip.itinerary.leg_b.scheduled_arrival)}</b>
                </span>
                <span>
                  Buffer<b>{trip.itinerary.transfer.transfer_duration_min} min</b>
                </span>
                <span>
                  Decide by<b>{trip.decision_deadline ? hhmm(trip.decision_deadline) : "--:--"}</b>
                </span>
              </div>
              <div className="upd">
                <span className={`tag ${trip.latest_status?.source === "live" ? "live" : trip.latest_status ? "sim" : "na"}`}>
                  {trip.latest_status?.source === "live" ? "LIVE" : trip.latest_status ? "SIMULATED" : "UNAVAILABLE"}
                </span>{" "}
                <span className={`trip-card-line c-${level}`}>{h.headline}</span>
              </div>
            </div>
            <div className="r">
              <span className={`status-dot dot-${level} sm`}>{LEVEL_LABEL[h.level]}</span>
              {trip.risk_status === "available" && trip.risk_assessment?.p_miss_pess != null && (
                <>
                  <div className="mono big-pct">{Math.round(trip.risk_assessment.p_miss_pess * 100)}%</div>
                  <div className="eyebrow">bad-day miss risk</div>
                </>
              )}
            </div>
          </article>
        ) : (
          <section className="card empty-state">
            <h2>No trips yet</h2>
            <p className="muted">Trips you add in this session show up here.</p>
          </section>
        )}
        <div className="grid-2">
          <section className="card">
            <h3 className="card-title">Latest alerts</h3>
            <p className="muted sub">Email only when risk goes up</p>
            {recent.length > 0 ? (
              recent.map((a, i) => (
                <div key={`${a.sent_at}-${i}`} className="mini-alert">
                  <b>{hhmm(a.sent_at)}</b>
                  <span className={`tag-lv t-${a.level}`}>{a.level}</span>
                  <span>{a.subject ?? a.message}</span>
                </div>
              ))
            ) : (
              <p className="muted">No alerts yet. They appear here once your trip is evaluated.</p>
            )}
          </section>
        </div>
      </div>
    </div>
  );
};

/* ---------- add trip: what we found ---------- */
export const WhatWeFound: React.FC<{ trip: TripResponse | null }> = ({ trip }) => {
  if (!trip) {
    return (
      <section className="card">
        <h3 className="card-title">What we found</h3>
        <p className="muted sub">From the timetable</p>
        <p className="muted">Enter your two trains and RAAHI checks the timetable and shows the time you have to change here.</p>
        <div className="note">Check that both trains run on your date. RAAHI does not book or confirm seats.</div>
      </section>
    );
  }
  const { leg_a, leg_b, transfer } = trip.itinerary;
  return (
    <section className="card" aria-label="What we found">
      <h3 className="card-title">What we found</h3>
      <p className="muted sub">From the timetable</p>
      <div className="found-row">
        <span className="tno">{leg_a.train_number}</span>
        <b>
          {leg_a.origin_station} {hhmm(leg_a.scheduled_departure)} → {transfer.station_code} {hhmm(leg_a.scheduled_arrival)}
        </b>
      </div>
      <div className="found-row">
        <span className="tno">{leg_b.train_number}</span>
        <b>
          {leg_b.origin_station} {hhmm(leg_b.scheduled_departure)} → {leg_b.destination_station} {hhmm(leg_b.scheduled_arrival)}
        </b>
      </div>
      <div className="stat">
        <div className="k">Time to change</div>
        <div className="stat-v">{transfer.transfer_duration_min} min planned</div>
        <div className="muted">You need about {transfer.buffer_profile.typical} min on a typical change.</div>
      </div>
      <div className="note">Check that both trains run on your date. RAAHI does not book or confirm seats.</div>
      <div className="chip-row">
        <span className="tag-lv t-GREEN">Timetable matches</span>
        <span className="tag-lv t-GREEN">Both trains found</span>
      </div>
    </section>
  );
};

/* ---------- backups ---------- */
export const BackupsView: React.FC<{ trip: TripResponse | null; onGoAdd: () => void }> = ({ trip, onGoAdd }) => {
  if (!trip) {
    return (
      <div>
        <PageHead title="Backup trains" sub="If you miss your connection, these leave next toward your destination." />
        <NoTrip onGo={onGoAdd} />
      </div>
    );
  }
  const st = trip.itinerary.transfer.station_name;
  const first = trip.next_services[0];
  return (
    <div>
      <PageHead
        title="Backup trains"
        sub={`If you miss ${trip.itinerary.leg_b.train_number} at ${st}, these leave next toward ${trip.itinerary.leg_b.destination_name}.`}
      />
      <section className="decide-banner">
        <div>
          <div className="k">Decide by</div>
          <div className="decide-huge">{trip.decision_deadline ? hhmm(trip.decision_deadline) : "--:--"}</div>
        </div>
        <p>
          {trip.decision_deadline_assumption} RAAHI does not book or confirm seats.
        </p>
      </section>
      <div className="grid-2 backups-grid">
        <div className="main-stack">
          {trip.next_services.length === 0 ? (
            <section className="card">
              <p className="muted">{trip.next_services_message}</p>
            </section>
          ) : (
            <section className="card" aria-label="Departure board">
              <h3 className="card-title">Departure board</h3>
              <p className="muted sub">Next trains from {st} toward {trip.itinerary.leg_b.destination_name}.</p>
              <div className="dboard" role="table" aria-label="Backup trains">
                <div className="h" role="row">
                  <span role="columnheader">TRAIN</span>
                  <span role="columnheader">NAME</span>
                  <span role="columnheader">DEP</span>
                  <span role="columnheader">ARR</span>
                  <span role="columnheader">WAIT</span>
                </div>
                {trip.next_services.map((svc, i) => (
                  <React.Fragment key={`${svc.train_number}-${svc.departure}`}>
                    <div className="rw" role="row">
                      <span role="cell">{svc.train_number}</span>
                      <span role="cell" className="nm">
                        {svc.train_name}{" "}
                        <span className={i === 0 ? "rec" : "rec rec-dim"}>{i === 0 ? "Best backup" : "Next after that"}</span>
                      </span>
                      <span role="cell">{hhmm(svc.departure)}</span>
                      <span role="cell">{hhmm(svc.arrival)}</span>
                      <span role="cell">{svc.wait_min} min wait</span>
                    </div>
                    {svc.same_times_as && svc.same_times_as.length > 0 && (
                      <div className="note board-note">
                        Same times as {svc.same_times_as.join(", ")}, on a different running day. Check which runs on your date.
                      </div>
                    )}
                  </React.Fragment>
                ))}
              </div>
            </section>
          )}
        </div>
        <section className="card">
          <h3 className="card-title">Good to know</h3>
          <p className="muted sub">Plain-language notes</p>
          <div className="note first">
            &quot;Same times as&quot; means the timetable matches another train number that runs on a different day. Check the one that runs on your date.
          </div>
          {first && (
            <div className="stat">
              <div className="k">Wait for the first backup</div>
              <div className="stat-v">{Math.floor(first.wait_min / 60)}h {first.wait_min % 60}m</div>
            </div>
          )}
          <div className="stat">
            <div className="k">If both fail</div>
            <div className="stat-v">Ask the station helpdesk</div>
          </div>
        </section>
      </div>
    </div>
  );
};

/* ---------- how it works (thresholds from docs/ALERT_POLICY.md) ---------- */
export const HowView: React.FC = () => (
  <div>
    <PageHead title="How RAAHI works" sub="No black box. Here is what the colours mean and where the numbers come from." />
    <div className="lvl-grid">
      <div className="lvl lvl-green"><span className="tag-lv t-GREEN">GREEN</span><h3>Safe</h3><p>Bad-day miss chance under 10%</p></div>
      <div className="lvl lvl-yellow"><span className="tag-lv t-YELLOW">YELLOW</span><h3>Keep an eye</h3><p>Bad-day chance 10% to 30%</p></div>
      <div className="lvl lvl-orange"><span className="tag-lv t-ORANGE">ORANGE</span><h3>At risk</h3><p>Bad-day chance 30% to 60%</p></div>
      <div className="lvl lvl-red"><span className="tag-lv t-RED">RED</span><h3>Probably miss</h3><p>Bad-day chance 60% or more</p></div>
    </div>
    <div className="grid-2 backups-grid">
      <section className="card">
        <h3 className="card-title">Where the numbers come from</h3>
        <div className="src-row"><span className="tag-lv t-GREEN">1</span><div><b>Timetable</b><div className="muted">Scheduled times and the gap at the change station.</div></div></div>
        <div className="src-row"><span className="tag-lv t-GREEN">2</span><div><b>Past runs</b><div className="muted">How trains this late usually behave on this stretch. N is shown on every result.</div></div></div>
        <div className="src-row"><span className="tag-lv t-GREEN">3</span><div><b>Live status</b><div className="muted">The latest report, with its age. Anything that is not real data is badged SIMULATED.</div></div></div>
      </section>
      <div className="main-stack">
        <section className="card">
          <h3 className="card-title">How sure we are</h3>
          <div className="sure-row"><b>Strong</b><span className="muted">many past runs</span></div>
          <div className="sure-row"><b>Moderate</b><span className="muted">fewer runs or older data</span></div>
          <div className="sure-row"><b>Limited</b><span className="muted">little history; treat with care</span></div>
        </section>
        <section className="card limits">
          <h3 className="card-title">Limits</h3>
          <p>RAAHI is decision support only. It does not book tickets or confirm seats, and live data can be late or missing.</p>
        </section>
      </div>
    </div>
  </div>
);

/* ---------- settings ---------- */

export const SettingsView: React.FC<{
  trip: TripResponse | null;
  christmas: boolean;
  onChristmas: (v: boolean) => void;
  motion?: MotionSettings;
  onMotion?: (key: keyof MotionSettings, value: boolean) => void;
}> = ({ trip, christmas, onChristmas, motion, onMotion }) => {
  const src = trip?.latest_status?.source;
  const srcText =
    src === "simulated"
      ? "Simulated: this trip is fed by the simulator and every reading is badged [SIMULATED]."
      : src === "live"
        ? "Live: this trip is using real train reports."
        : trip
          ? "No live reports yet: risk is based on the timetable."
          : "Add a trip to see where its data comes from.";
  return (
    <div>
      <PageHead title="Settings" sub="How alerts work, where data comes from, and how RAAHI looks." />
      <div className="grid-2 backups-grid">
        <section className="card">
          <h3 className="card-title">Alerts</h3>
          <p className="muted">These are the rules the alert engine really uses. They are not editable in this version.</p>
          <div className="set-row first">
            <div><b>Email alerts</b><div className="muted">Sent by email through AWS. Texts and Telegram are not built.</div></div>
            <span className="chip">{trip?.email ? "On for this trip" : "No email on this trip"}</span>
          </div>
          <div className="set-row">
            <div><b>When you get an email</b><div className="muted">Only when risk goes up, and not again within 10 minutes. One reminder when your decision deadline is under 15 minutes away.</div></div>
          </div>
          <div className="set-row">
            <div><b>If updates stop</b><div className="muted">One notice when your train has been silent for 60 minutes or more and is due at the change station within 90 minutes.</div></div>
          </div>
          <div className="set-row">
            <div><b>Check every</b><div className="muted">The cloud watcher looks at each trip every 15 minutes.</div></div>
            <span className="chip">15 min</span>
          </div>
          <div className="set-row">
            <div><b>Email address</b><div className="muted">{trip?.email ?? "Added per trip when you add it."}</div></div>
          </div>
        </section>
        <div className="main-stack">
          <section className="card">
            <h3 className="card-title">Data</h3>
            <div className="set-row first">
              <div>
                <b>Train status for this trip</b>
                <div className="muted">{srcText}</div>
              </div>
              <span className="chip">{src === "live" ? "Live" : src === "simulated" ? "Simulated" : "Timetable"}</span>
            </div>
            <p className="hint">Real reports need a live feed key on the server. Simulated data is always labelled.</p>
          </section>
          <section className="card">
            <h3 className="card-title">Look</h3>
            <p className="muted sub">Changes the whole app at once. Remembered in this browser.</p>
            <div className="themes" role="group" aria-label="Theme previews">
              <button type="button" className={`tp${christmas ? "" : " on"}`} aria-pressed={!christmas} onClick={() => onChristmas(false)}>
                <div className="tp-sw" aria-hidden="true">
                  <div style={{ background: "#103C2E" }} />
                  <div style={{ background: "#F3EBDD" }}><i style={{ background: "#174D3A", display: "block" }} /></div>
                </div>
                <b>Heritage Express</b>
                <div className="hint">Ivory, railway green, brass</div>
              </button>
              <button type="button" className={`tp${christmas ? " on" : ""}`} aria-pressed={christmas} onClick={() => onChristmas(true)}>
                <div className="tp-sw" aria-hidden="true">
                  <div style={{ background: "#142522" }} />
                  <div style={{ background: "#101B19" }}><i style={{ background: "#E8BD68", display: "block" }} /></div>
                </div>
                <b>Christmas: Midnight Express</b>
                <div className="hint">Forest, gold, winter night</div>
              </button>
            </div>
            <div className="set-row">
              <div><b>Christmas theme</b><div className="muted">Festive colours. Remembered in this browser.</div></div>
              <button
                type="button"
                role="switch"
                aria-checked={christmas}
                aria-label="Christmas theme"
                className={`switch${christmas ? " on" : ""}`}
                onClick={() => onChristmas(!christmas)}
              />
            </div>
          </section>
          {motion && onMotion && (
            <section className="card" aria-label="Motion">
              <h3 className="card-title">Motion</h3>
              <p className="muted sub">Only effects that exist in the app. Reduced motion is also honoured automatically from your device settings.</p>
              {(
                [
                  ["train", "Moving train on the timeline"],
                  ["snow", "Snowfall (Christmas theme)"],
                  ["reduce", "Reduced motion"],
                ] as const
              ).map(([key, label], i) => (
                <div key={key} className={`set-row${i === 0 ? " first" : ""}`}>
                  <div><b>{label}</b></div>
                  <button
                    type="button"
                    role="switch"
                    aria-checked={motion[key]}
                    aria-label={label}
                    className={`switch${motion[key] ? " on" : ""}`}
                    onClick={() => onMotion(key, !motion[key])}
                  />
                </div>
              ))}
            </section>
          )}
        </div>
      </div>
    </div>
  );
};

export { formatIst, Ico };
