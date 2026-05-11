"""Tests for services/incident_report.py — accessor helpers + parsing."""
from __future__ import annotations

from services.incident_report import (
    _get_stage,
    _get_score,
    _get_people,
    _get_label,
    _parse_gemini_json,
    _empty_report,
)


class TestAccessors:
    def test_nested_alert_stage(self):
        e = {"alert": {"stage": "C", "score": 0.9}}
        assert _get_stage(e) == "C"
        assert _get_score(e) == 0.9

    def test_flat_alert_stage(self):
        # Flat fallback only triggers when 'alert' is non-dict (e.g. None).
        e = {"alert": None, "alert_stage": "B", "alert_score": 0.55}
        assert _get_stage(e) == "B"
        assert _get_score(e) == 0.55

    def test_missing_alert_defaults(self):
        assert _get_stage({}) == "none"
        assert _get_score({}) == 0.0

    def test_nested_detections(self):
        e = {"detections": {"people_count": 3}}
        assert _get_people(e) == 3

    def test_flat_people_count(self):
        e = {"detections": None, "people_count": 4}
        assert _get_people(e) == 4

    def test_nested_event_label(self):
        e = {"event": {"label": "loitering"}}
        assert _get_label(e) == "loitering"

    def test_flat_event_type(self):
        e = {"event": None, "event_type": "trespassing"}
        assert _get_label(e) == "trespassing"


class TestParseGeminiJson:
    def test_clean_json(self):
        raw = '{"severity": "high", "classification": "assault"}'
        out = _parse_gemini_json(raw)
        assert out["severity"] == "high"
        assert out["classification"] == "assault"

    def test_strips_code_fences(self):
        raw = '```json\n{"a": 1}\n```'
        out = _parse_gemini_json(raw)
        assert out == {"a": 1}

    def test_empty_input(self):
        assert _parse_gemini_json("") == {}

    def test_garbage_falls_back_to_skeleton(self):
        out = _parse_gemini_json("not json at all here")
        assert "executive_summary" in out
        assert out["classification"] == "other"


class TestEmptyReport:
    def test_shape(self):
        r = _empty_report("test_mp4", "test.mp4")
        # Required keys
        for k in ("report_id", "video_id", "video_name", "generated_at",
                  "classification", "severity", "executive_summary"):
            assert k in r
        assert r["severity"] == "low"
        assert r["classification"] == "normal_activity"

    def test_report_id_format(self):
        r = _empty_report("abc", "abc.mp4")
        assert r["report_id"].startswith("RPT-")
        assert r["report_id"].endswith("-EMPTY")
