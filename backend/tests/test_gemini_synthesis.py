"""Tests for services/gemini_synthesis.py — JSON cleaner + time formatter."""
from __future__ import annotations

import json

import pytest
from hypothesis import given, settings as hyp_settings, strategies as st

from services.gemini_synthesis import _clean_json_string, _fmt_time, _default_synthesis


class TestCleanJsonString:
    def test_passthrough_clean_json(self):
        raw = '{"summary": "hello world", "risk_level": "low"}'
        cleaned = _clean_json_string(raw)
        # Must remain valid JSON.
        assert json.loads(cleaned) == json.loads(raw)

    def test_unescaped_newline_in_string_is_escaped(self):
        raw = '{"summary": "line1\nline2"}'
        cleaned = _clean_json_string(raw)
        # json.loads should now succeed
        parsed = json.loads(cleaned)
        assert parsed["summary"] == "line1\nline2"

    def test_embedded_unescaped_quote(self):
        # Mimics: {"summary": "the video "test.mp4" shows..."}
        raw = '{"summary": "the video "test.mp4" shows fighting"}'
        cleaned = _clean_json_string(raw)
        parsed = json.loads(cleaned)
        assert 'test.mp4' in parsed["summary"]

    def test_tab_inside_string(self):
        raw = '{"a": "x\ty"}'
        cleaned = _clean_json_string(raw)
        assert json.loads(cleaned)["a"] == "x\ty"

    def test_control_char_inside_string(self):
        raw = '{"a": "x\x01y"}'  # SOH char
        cleaned = _clean_json_string(raw)
        assert json.loads(cleaned)["a"] == "x\x01y"

    def test_already_escaped_passes_through(self):
        raw = r'{"a": "x\ny"}'
        cleaned = _clean_json_string(raw)
        # Should not double-escape
        assert json.loads(cleaned)["a"] == "x\ny"

    @given(st.dictionaries(
        st.text(alphabet="abcdefghij", min_size=1, max_size=8),
        st.text(min_size=0, max_size=40),
        min_size=1, max_size=5,
    ))
    @hyp_settings(max_examples=30, deadline=None)
    def test_property_round_trip(self, payload):
        raw = json.dumps(payload, ensure_ascii=False)
        # Cleaning valid JSON should produce valid JSON that parses to the same dict.
        cleaned = _clean_json_string(raw)
        assert json.loads(cleaned) == payload


class TestFmtTime:
    def test_zero(self):
        assert _fmt_time(0) == "0:00"

    def test_one_minute(self):
        assert _fmt_time(60) == "1:00"

    def test_pads_seconds(self):
        assert _fmt_time(5) == "0:05"
        assert _fmt_time(125) == "2:05"

    def test_truncates_subseconds(self):
        assert _fmt_time(59.9) == "0:59"


class TestDefaultSynthesis:
    def test_empty_events(self):
        out = _default_synthesis([], "demo.mp4")
        assert out["summary"]
        assert out["risk_level"] == "medium"
        assert out["intent"]

    def test_extracts_unique_labels(self):
        events = [
            {"event": {"label": "person_walking"}},
            {"event": {"label": "person_walking"}},
            {"event": {"label": "fight"}},
        ]
        out = _default_synthesis(events, "v.mp4")
        assert set(out["intent"]) == {"person_walking", "fight"}
