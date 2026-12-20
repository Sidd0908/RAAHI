import React from "react";
import type { RiskLabel } from "../types";
import { RISK_SYMBOL } from "./Signs";

const COLOR: Record<RiskLabel, string> = {
  GREEN: "var(--green)",
  YELLOW: "var(--yfill)",
  ORANGE: "var(--ofill)",
  RED: "var(--red)",
};

/**
 * Half-circle gauge. The arc fills to the real miss probability (0..1) and the level is always
 * spelled out as a word with a symbol next to the colour, never colour alone.
 */
export const RiskDial: React.FC<{ probability: number; label: RiskLabel; caption: string }> = ({
  probability,
  label,
  caption,
}) => {
  const pct = Math.max(0, Math.min(100, Math.round(probability * 100)));
  const len = 173; // arc length of the half circle (r = 55)
  return (
    <div className="gauge">
      <svg viewBox="0 0 130 80" role="img" aria-label={`${caption}: ${pct} percent, ${label}`}>
        <path d="M10 70A55 55 0 0 1 120 70" fill="none" stroke="var(--track)" strokeWidth="12" strokeLinecap="round" />
        <path
          className="gauge-fill"
          d="M10 70A55 55 0 0 1 120 70"
          fill="none"
          stroke={COLOR[label]}
          strokeWidth="12"
          strokeLinecap="round"
          strokeDasharray={len}
          strokeDashoffset={len - (len * pct) / 100}
        />
        <text x="65" y="62" textAnchor="middle" fontFamily="var(--font-board)" fontSize="24" fontWeight="800" fill="currentColor">
          {pct}%
        </text>
      </svg>
      <div className="read">
        <span className="eyebrow">{caption}</span>
        <span className={`risk ${label}`}>
          {RISK_SYMBOL[label]} {label}
        </span>
      </div>
    </div>
  );
};
