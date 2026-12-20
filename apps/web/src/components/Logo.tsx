import React from "react";

/** RAAHI mark: gold ring, a rising route and a dashed track. Shown on the always-dark sidebar. */
export const LogoMark: React.FC<{ size?: number }> = ({ size = 36 }) => (
  <svg
    className="logo-svg"
    width={size}
    height={size}
    viewBox="0 0 36 36"
    aria-hidden="true"
    focusable="false"
  >
    <circle cx="18" cy="18" r="16" fill="#103C2E" stroke="#D5A64B" strokeWidth="2" />
    <path d="M8 24l7-12 4 7 3-4 6 9z" fill="#D5A64B" />
    <path d="M6 28h24" stroke="#fff" strokeWidth="2" strokeDasharray="3 3" />
  </svg>
);
