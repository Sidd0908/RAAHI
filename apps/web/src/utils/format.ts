import type { RiskLabel } from "../types";

const RISK_SEVERITY: Record<RiskLabel, number> = {
  GREEN: 0,
  YELLOW: 1,
  ORANGE: 2,
  RED: 3,
};

/** Today's calendar date in India (Asia/Kolkata) as YYYY-MM-DD, whatever the browser's time zone. */
export function todayIst(now: Date = new Date()): string {
  return new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata", year: "numeric", month: "2-digit", day: "2-digit" }).format(now);
}

export function formatIst(iso: string | null): string {
  if (!iso) return "Unavailable";
  const match = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})/.exec(iso);
  if (match) {
    return `${match[1]} ${match[2]} IST`;
  }
  return iso;
}

export function formatDuration(minutes: number): string {
  const safe = Math.max(0, Math.round(minutes));
  const hrs = Math.floor(safe / 60);
  const mins = safe % 60;
  return hrs > 0 ? `${hrs}h ${mins}m` : `${mins}m`;
}

export function riskSeverity(label: RiskLabel): number {
  return RISK_SEVERITY[label];
}

export function worstRiskLabel(labels: RiskLabel[]): RiskLabel | null {
  if (labels.length === 0) return null;
  return labels.reduce((worst, cur) =>
    RISK_SEVERITY[cur] > RISK_SEVERITY[worst] ? cur : worst,
  );
}
