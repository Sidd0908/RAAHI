import React from "react";

/** RAAHI route-badge mark: teal circle, curved route, two coral stops. Colours follow the theme. */
export const LogoMark: React.FC<{ size?: number }> = ({ size = 36 }) => (
  <svg
    className="logo-svg"
    width={size}
    height={size}
    viewBox="0 0 64 64"
    aria-hidden="true"
    focusable="false"
  >
    <circle cx="32" cy="32" r="30" fill="var(--teal-badge, #1f8a80)" />
    <path
      d="M42 18C26 14 20 28 32 32S38 50 22 46"
      fill="none"
      stroke="#fff"
      strokeWidth="5"
      strokeLinecap="round"
    />
    <circle cx="43" cy="18" r="5.5" fill="#f0654f" />
    <circle cx="21" cy="46" r="5.5" fill="#f0654f" />
  </svg>
);
