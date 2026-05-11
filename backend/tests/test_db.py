"""Tests for services/db.py — CRUD round-trips on a tmp SQLite file."""
from __future__ import annotations

from typing import List, Dict

import pytest

from services import db


@pytest.fixture
def empty_db(fresh_db):
    """fresh_db comes from conftest — already initialized."""
    return fresh_db


def test_init_creates_tables(empty_db):
    # Connect and inspect schema
    with db.get_conn() as conn:
        names = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()}
    for required in ("videos", "events", "tracks", "video_summaries", "chat_messages"):
        assert required in names


def test_insert_and_list_video(empty_db):
    db.insert_video(
        video_id="test_mp4",
        name="test.mp4",
        duration_s=60.0,
        total_events=3,
        total_alerts=1,
        processing_time_s=12.3,
        gpu="A100",
    )
    videos = db.list_videos()
    assert len(videos) == 1
    assert videos[0]["name"] == "test.mp4"
    assert videos[0]["total_events"] == 3


def test_insert_and_get_events(empty_db, sample_events: List[Dict]):
    db.insert_video(
        video_id="test_mp4", name="test.mp4", duration_s=40.0,
        total_events=3, total_alerts=2, processing_time_s=1.0, gpu="A100",
    )
    n = db.insert_events("test_mp4", sample_events)
    assert n == 3

    fetched = db.get_events(video_id="test_mp4")
    assert len(fetched) == 3
    # round-trips via raw_json
    assert {e["clip_id"] for e in fetched} == {"c00_w0001", "c00_w0002", "c00_w0003"}


def test_get_alerts_filters_correctly(empty_db, sample_events: List[Dict]):
    db.insert_video("test_mp4", "test.mp4", 40.0, 3, 2, 1.0, "A100")
    db.insert_events("test_mp4", sample_events)
    alerts = db.get_alerts(video_id="test_mp4")
    # Only events with alert_stage != 'none' come back: c00_w0002 (A) + c00_w0003 (C)
    assert len(alerts) == 2
    stages = {e.get("alert", {}).get("stage") for e in alerts}
    assert stages == {"A", "C"}


def test_get_event_by_id(empty_db, sample_events: List[Dict]):
    db.insert_video("test_mp4", "test.mp4", 40.0, 3, 2, 1.0, "A100")
    db.insert_events("test_mp4", sample_events)
    one = db.get_event_by_id("c00_w0002")
    assert one is not None
    assert one["clip_id"] == "c00_w0002"
    assert db.get_event_by_id("nonexistent") is None


def test_video_summary_round_trip(empty_db):
    db.insert_video("test_mp4", "test.mp4", 40.0, 0, 0, 1.0, "A100")
    db.save_video_summary("test_mp4", {
        "summary": "All good.",
        "intent": ["normal_activity"],
        "key_moments": [{"time": "0:05", "description": "person walking"}],
        "risk_level": "low",
        "tags": ["routine"],
    })
    got = db.get_video_summary("test_mp4")
    assert got["summary"] == "All good."
    assert got["intent"] == ["normal_activity"]
    assert got["risk_level"] == "low"
    assert got["tags"] == ["routine"]


def test_video_summary_missing_returns_none(empty_db):
    assert db.get_video_summary("never_uploaded") is None


def test_chat_history_round_trip(empty_db):
    db.insert_video("test_mp4", "test.mp4", 40.0, 0, 0, 1.0, "A100")
    db.save_chat_message("test_mp4", "user", "what happened?")
    db.save_chat_message("test_mp4", "assistant", "Two people walked by.")
    hist = db.get_chat_history("test_mp4")
    assert len(hist) == 2
    assert hist[0]["role"] == "user"
    assert hist[1]["content"] == "Two people walked by."


def test_stats_counts(empty_db, sample_events: List[Dict]):
    db.insert_video("test_mp4", "test.mp4", 40.0, 3, 2, 1.0, "A100")
    db.insert_events("test_mp4", sample_events)
    stats = db.get_stats()
    assert stats["total_videos"] == 1
    assert stats["total_events"] == 3
    assert stats["total_alerts"] == 2  # 2 events have non-'none' stages
    assert stats["latest_video"]["name"] == "test.mp4"


def test_timeline_returns_markers(empty_db, sample_events: List[Dict]):
    db.insert_video("test_mp4", "test.mp4", 40.0, 3, 2, 1.0, "A100")
    db.insert_events("test_mp4", sample_events)
    markers = db.get_timeline(video_id="test_mp4")
    assert len(markers) == 3
    # Sorted ascending by start
    starts = [m["start"] for m in markers]
    assert starts == sorted(starts)


def test_utc_now_iso_is_z_suffixed():
    s = db._utc_now_iso()
    assert s.endswith("Z")
    # Looks like an ISO timestamp
    assert "T" in s and len(s) > 19
