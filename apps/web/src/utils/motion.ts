/** Motion switches the Settings page controls. Each one maps to an effect that really exists in the app. */
export interface MotionSettings {
  train: boolean;
  snow: boolean;
  reduce: boolean;
}

export const DEFAULT_MOTION: MotionSettings = { train: true, snow: true, reduce: false };
const KEY = "raahi.motion";

export function loadMotion(): MotionSettings {
  try {
    const raw = window.localStorage.getItem(KEY);
    if (!raw) return DEFAULT_MOTION;
    const p = JSON.parse(raw) as Partial<MotionSettings>;
    return {
      train: p.train !== false,
      snow: p.snow !== false,
      reduce: p.reduce === true,
    };
  } catch {
    return DEFAULT_MOTION;
  }
}

export function saveMotion(m: MotionSettings): void {
  try {
    window.localStorage.setItem(KEY, JSON.stringify(m));
  } catch {
    /* private mode: ignore */
  }
}
