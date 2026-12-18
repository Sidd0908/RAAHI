"""The committed RiskAssessment fixtures must match the contract in docs/API_CONTRACTS.md."""

from __future__ import annotations

import json
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
SAMPLES = REPO_ROOT / "data/samples/risk_assessments.json"
CONTRACTS = REPO_ROOT / "docs/API_CONTRACTS.md"

LABELS = {"GREEN", "YELLOW", "ORANGE", "RED"}
STALENESS = {"fresh", "aging", "stale", "silent"}


def _contract_fields(section: str) -> list[str]:
    text = CONTRACTS.read_text(encoding="utf-8")
    start = text.index(f"### {section}")
    end = text.find("\n### ", start + 1)
    block = text[start:end if end != -1 else None]
    return re.findall(r"^\| `([a-z_]+)` \|", block, flags=re.M)


def _samples() -> list[dict]:
    return json.loads(SAMPLES.read_text(encoding="utf-8"))["samples"]


def test_fixture_fields_match_contract_exactly():
    fields = _contract_fields("RiskAssessment")
    assert len(fields) == 17
    for s in _samples():
        assert list(s["risk_assessment"].keys()) == fields, s["scenario"]


def test_fixture_values_are_in_range():
    samples = _samples()
    assert samples
    for s in samples:
        r = s["risk_assessment"]
        assert r["risk_label"] in LABELS
        assert r["staleness_state"] in STALENESS
        st = s["status_event"]                               # every status input is simulated
        assert r["is_simulated"] is (st is not None and st["source"] == "simulated")
        assert r["transfer_id"] == s["transfer"]["transfer_id"]
        for key in ("p_miss_typ", "p_miss_pess"):
            assert r[key] is None or 0.0 <= r[key] <= 1.0
        if r["p_miss_typ"] is not None and r["p_miss_pess"] is not None:
            assert r["p_miss_pess"] >= r["p_miss_typ"]
        assert r["reasons"], "every assessment explains itself"


def test_fixtures_cover_every_staleness_rule():
    states = {s["risk_assessment"]["staleness_state"] for s in _samples()}
    assert {"fresh", "stale", "silent"} <= states
