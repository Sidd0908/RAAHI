import React, { useMemo } from "react";

/** Winter-night skyline under the page header (Christmas theme). Decorative only. */
export const Skyline: React.FC = () => (
  <svg className="skyline" viewBox="0 0 900 70" preserveAspectRatio="none" aria-hidden="true" focusable="false">
    <path
      d="M0 70V48l30-14 30 14v22h40V40h18l12-10 12 10h18v30h60V50l25-18 25 18v20h80V44h30v26h120V38l20-14 20 14v32h90V52h24V30l14-10 14 10v40h120V46h40v24z"
      fill="#142522"
    />
    <g fill="#E8BD68">
      <rect x="40" y="48" width="6" height="8" />
      <rect x="262" y="42" width="6" height="8" />
      <rect x="535" y="46" width="6" height="8" />
      <rect x="760" y="40" width="6" height="8" />
    </g>
    <path d="M0 66h900" stroke="#E8BD68" strokeWidth="2" strokeDasharray="10 6" opacity=".6" />
  </svg>
);

/** Snow behind the content. Fixed layer, pointer-events none, hidden by the motion settings. */
export const Snow: React.FC = () => {
  const flakes = useMemo(
    () =>
      Array.from({ length: 46 }, (_, i) => {
        // deterministic pseudo-random spread so renders are stable
        const a = (i * 9301 + 49297) % 233280;
        const r1 = a / 233280;
        const r2 = ((i * 7919 + 1237) % 1000) / 1000;
        const r3 = ((i * 6007 + 331) % 1000) / 1000;
        const size = 2 + r2 * 3;
        return {
          key: i,
          style: {
            left: `${r1 * 100}%`,
            width: `${size}px`,
            height: `${size}px`,
            animationDuration: `${9 + r3 * 12}s`,
            animationDelay: `-${r2 * 20}s`,
            ["--dx" as string]: `${r3 * 60 - 30}px`,
          } as React.CSSProperties,
        };
      }),
    [],
  );
  return (
    <div className="snow" aria-hidden="true">
      {flakes.map((f) => (
        <i key={f.key} className="flake" style={f.style} />
      ))}
    </div>
  );
};
