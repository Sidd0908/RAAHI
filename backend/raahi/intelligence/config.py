"""Tunable product settings for transfer risk and the alert policy.

Every value here is a starting assumption from the Fog Mode roadmap v3 (sections 2 and 3),
not a finding from the data. Tune them with the simulator and the backtest, and record
any change and its reason in docs/ALERT_POLICY.md.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class BufferProfile:
    """Minutes needed to change platforms at the transfer station."""
    minimum: int
    typical: int
    maximum: int

    def __post_init__(self):
        if not (0 <= self.minimum <= self.typical <= self.maximum):
            raise ValueError(f"Buffer profile must satisfy 0 <= min <= typical <= max, got {self}")

    def as_dict(self) -> dict:
        return {"min": self.minimum, "typical": self.typical, "max": self.maximum}


# Roadmap section 3. Application assumptions, not station data. The user picks one and may override it.
BUFFER_PROFILES = {
    "same_platform": BufferProfile(8, 12, 20),
    "different_platform": BufferProfile(15, 25, 35),   # default
    "big_junction": BufferProfile(20, 35, 50),
}
DEFAULT_TRANSFER_TYPE = "different_platform"


@dataclass(frozen=True)
class RiskConfig:
    # Data age states, minutes (roadmap 2.2)
    fresh_max_min: float = 10
    aging_max_min: float = 30
    silent_after_min: float = 60

    # Staleness penalty p = lambda * max(0, age - grace), capped (roadmap 2.2)
    staleness_lambda: float = 0.2
    staleness_grace_min: float = 10
    staleness_cap_min: float = 20

    # Risk levels on pessimistic / typical P(miss) (roadmap 2.3)
    yellow_p_pess: float = 0.10
    orange_p_pess: float = 0.30
    red_p_pess: float = 0.60
    orange_p_typ: float = 0.30

    # Degraded mode: pessimistic slack thresholds in minutes when no P(miss) is possible
    degraded_red_slack: float = 0
    degraded_orange_slack: float = 10
    degraded_yellow_slack: float = 20

    buffer_profiles: dict = field(default_factory=lambda: dict(BUFFER_PROFILES))


DEFAULT_RISK_CONFIG = RiskConfig()


@dataclass(frozen=True)
class AlertConfig:
    """When to send (roadmap 2.4). Starting values, to tune with the simulator and backtest."""
    cooldown_min: float = 10            # no second message within this window unless the level rose
    lead_time_min: float = 15           # decision deadline closer than this: send now, say time left
    silent_notice_window_min: float = 90  # silent feed and transfer within this: one notice
    all_clear_greens: int = 2           # consecutive GREEN evaluations before the all-clear
    history_limit: int = 50             # rows returned by the alert history endpoint


DEFAULT_ALERT_CONFIG = AlertConfig()
