"""Tests for services/ingest.py — _validate_synthesis safety net."""
from __future__ import annotations

from services.ingest import _validate_synthesis


def _ev(label: str = "", stage: str = "none") -> dict:
    return {
        "event": {"label": label, "confidence": 0.5},
        "alert": {"stage": stage, "score": 0.5 if stage != "none" else 0.0},
    }


class TestValidateSynthesis:
    def test_empty_events_passthrough(self):
        s = {"intent": ["normal_activity"], "risk_level": "low"}
        out = _validate_synthesis(s, [])
        assert out is s  # no mutation

    def test_threat_ratio_overrides_normal_intent(self):
        # 4 of 5 clips have a threat label -> intent should be overridden.
        events = [
            _ev("physical_altercation", "C"),
            _ev("physical_altercation", "C"),
            _ev("physical_altercation", "C"),
            _ev("physical_altercation", "B"),
            _ev("person_walking", "none"),
        ]
        s = {"intent": ["normal_activity"], "risk_level": "low"}
        out = _validate_synthesis(s, events)
        # No longer normal_activity
        assert "normal_activity" not in out["intent"]
        # Risk bumped (4/5 = 0.8 >= 0.5 -> high)
        assert out["risk_level"] == "high"

    def test_threat_below_threshold_keeps_intent(self):
        # 1 of 5 = 20% < 30% threshold
        events = [_ev("physical_altercation", "C")] + [_ev("walking", "none")] * 4
        s = {"intent": ["normal_activity"], "risk_level": "low"}
        out = _validate_synthesis(s, events)
        assert out["intent"] == ["normal_activity"]

    def test_alert_ratio_bumps_risk_to_medium(self):
        # 3 of 4 clips have alerts; risk is low -> should bump to medium.
        events = [
            _ev("loitering", "A"),
            _ev("loitering", "A"),
            _ev("trespassing", "B"),
            _ev("walking", "none"),
        ]
        s = {"intent": ["suspicious"], "risk_level": "low"}
        out = _validate_synthesis(s, events)
        assert out["risk_level"] == "medium"

    def test_does_not_lower_risk(self):
        # If synthesis says 'high', we never lower.
        events = [_ev("walking", "none")] * 5
        s = {"intent": ["suspicious"], "risk_level": "high"}
        out = _validate_synthesis(s, events)
        assert out["risk_level"] == "high"

    def test_known_label_maps_to_known_intent(self):
        events = [_ev("theft_detected", "C"), _ev("theft_detected", "C"), _ev("theft_detected", "B")]
        s = {"intent": ["normal_activity"], "risk_level": "low"}
        out = _validate_synthesis(s, events)
        assert "theft" in out["intent"]
