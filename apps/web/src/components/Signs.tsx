import React from "react";

/** Station sign: code in mono on a dark board, name underneath. Interchange stations are burgundy. */
export const Sign: React.FC<{ code: string; name?: string; interchange?: boolean }> = ({ code, name, interchange }) => (
  <span className={`sign${interchange ? " ic" : ""}`}>
    <b>{code}</b>
    {name && <span>{name}</span>}
  </span>
);

/** Two-leg route drawn from real stations. `progress`: 0 = no live report, 1 = leg 1 in progress. */
export const SignRoute: React.FC<{
  from: { code: string; name?: string };
  via: { code: string; name?: string };
  to: { code: string; name?: string };
  progress: 0 | 1;
  delayed?: boolean;
  showTrain?: boolean;
}> = ({ from, via, to, progress, delayed, showTrain }) => (
  <div className="sroute">
    <Sign code={from.code} name={from.name} />
    <div className={`ln ${progress > 0 ? "done" : ""}`} />
    <Sign code={via.code} name={via.name} interchange />
    <div className={`ln${delayed ? " late" : ""}`}>
      {showTrain && progress > 0 && (
        <svg className="train" viewBox="0 0 34 20" aria-hidden="true">
          <rect x="1" y="3" width="30" height="13" rx="5" fill="var(--accent)" />
          <rect x="5" y="6" width="5" height="5" rx="1.2" fill="var(--wind)" />
          <rect x="12" y="6" width="5" height="5" rx="1.2" fill="var(--wind)" />
          <rect x="19" y="6" width="5" height="5" rx="1.2" fill="var(--wind)" />
          <path d="M31 8 l3 3 -3 3z" fill="var(--accent)" />
          <circle cx="8" cy="17" r="2" fill="var(--ink)" />
          <circle cx="24" cy="17" r="2" fill="var(--ink)" />
        </svg>
      )}
    </div>
    <Sign code={to.code} name={to.name} />
  </div>
);

export const RISK_SYMBOL = { GREEN: "\u2713", YELLOW: "\u25D4", ORANGE: "\u25B2", RED: "\u2715" } as const;
