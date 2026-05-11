"""Tests for api/main.py — pure helpers + FastAPI TestClient on safe routes."""
from __future__ import annotations

import os
from typing import Dict

import pytest
from fastapi.testclient import TestClient

from api.main import _safe_filename, _set_job, _set_progress, app


# ─── _safe_filename ─────────────────────────────────────────────────────────

class TestSafeFilename:
    def test_basic(self):
        assert _safe_filename("video.mp4") == "video.mp4"

    def test_spaces_become_underscore(self):
        # Spaces are NOT in [A-Za-z0-9._-] so they get replaced.
        out = _safe_filename("My Video.mp4")
        assert " " not in out
        assert out.endswith(".mp4")

    def test_path_traversal_stripped(self):
        # The dangerous case.
        out = _safe_filename("../../etc/passwd")
        assert "/" not in out
        assert ".." not in out
        assert out == "passwd"

    def test_windows_traversal_stripped(self):
        out = _safe_filename("..\\..\\windows\\system32\\cmd.exe")
        assert "\\" not in out
        assert out.endswith("cmd.exe")

    def test_empty_returns_default(self):
        # Empty after sanitization should fall back.
        assert _safe_filename("...") == "upload.bin"

    def test_max_length(self):
        long = "a" * 500 + ".mp4"
        out = _safe_filename(long)
        assert len(out) <= 200


# ─── _set_job + eviction ────────────────────────────────────────────────────

class TestPersistentJobs:
    """Replaces the previous in-memory _jobs eviction tests. Now backed by
    the `jobs` SQLite table — durable across restarts, no LRU cap."""

    def test_set_and_get_round_trip(self):
        from services.db import get_job, delete_job
        _set_job("jobtest_1", {"status": "queued", "progress": 0})
        row = get_job("jobtest_1")
        assert row is not None
        assert row["status"] == "queued"
        assert row["progress"] == 0
        delete_job("jobtest_1")

    def test_update_preserves_created_at(self):
        """Updating a row should keep created_at fixed but bump updated_at."""
        from services.db import get_job, delete_job
        import time as _t
        _set_job("jobtest_2", {"status": "queued"})
        first = get_job("jobtest_2")
        _t.sleep(0.01)
        _set_job("jobtest_2", {"status": "processing", "progress": 35})
        second = get_job("jobtest_2")
        assert second is not None and first is not None
        assert second["created_at"] == first["created_at"]
        assert second["updated_at"] >= first["updated_at"]
        assert second["status"] == "processing"
        assert second["progress"] == 35
        delete_job("jobtest_2")

    def test_set_progress_does_not_clobber_status(self):
        """_set_progress is a partial-update that must NOT erase status."""
        from services.db import get_job, delete_job
        _set_job("jobtest_3", {"status": "processing", "progress": 10})
        _set_progress("jobtest_3", 75)
        row = get_job("jobtest_3")
        assert row is not None
        assert row["status"] == "processing"   # status survives
        assert row["progress"] == 75
        delete_job("jobtest_3")

    def test_set_progress_noop_when_row_missing(self):
        """No-op (and no exception) if the row hasn't been created yet."""
        from services.db import get_job
        _set_progress("never_existed_for_progress", 50)
        assert get_job("never_existed_for_progress") is None


# ─── Health endpoint (TestClient) ───────────────────────────────────────────

@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


class TestHealthEndpoints:
    def test_health(self, client: TestClient):
        r = client.get("/api/health")
        assert r.status_code == 200
        assert r.json()["status"] == "ok"

    def test_health_live(self, client: TestClient):
        r = client.get("/api/health/live")
        assert r.status_code == 200

    def test_health_ready_shape(self, client: TestClient):
        r = client.get("/api/health/ready")
        # 200 or 503 — both have "deps" key
        body = r.json() if r.status_code == 200 else r.json().get("detail", {})
        assert "deps" in body
        assert "sqlite" in body["deps"]
        assert "gemini" in body["deps"]


class TestSimilarClipsEndpoint:
    def test_soft_fails_when_vectordb_unreachable(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ):
        """If the underlying search throws (Cortex down, missing clip, etc.),
        the endpoint returns 200 with an empty list rather than a 500 — keeps
        the UI usable in degraded mode."""
        def _boom(*args, **kwargs):
            raise RuntimeError("cortex unreachable")
        import services.vectordb as vdb
        monkeypatch.setattr(vdb, "search_similar_to_event", _boom)

        r = client.get("/api/clips/some_clip/similar")
        assert r.status_code == 200
        body = r.json()
        assert body["count"] == 0
        assert body["matches"] == []
        assert "error" in body

    def test_returns_matches_from_vectordb(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ):
        fake = [
            {"clip_id": "c01_w0001", "video_id": "other_mp4", "similarity": 0.91, "caption": "fight scene"},
            {"clip_id": "c02_w0005", "video_id": "other2_mp4", "similarity": 0.87, "caption": "altercation"},
        ]
        import services.vectordb as vdb
        monkeypatch.setattr(vdb, "search_similar_to_event", lambda **k: fake)

        r = client.get("/api/clips/c00_w0003/similar?top_k=5&cross_video=true")
        assert r.status_code == 200
        body = r.json()
        assert body["clip_id"] == "c00_w0003"
        assert body["count"] == 2
        assert body["matches"][0]["clip_id"] == "c01_w0001"
        assert body["cross_video"] is True

    def test_top_k_bounds_enforced(self, client: TestClient):
        # FastAPI Query(le=50) should reject top_k > 50
        r = client.get("/api/clips/c00/similar?top_k=999")
        assert r.status_code == 422
        r = client.get("/api/clips/c00/similar?top_k=0")
        assert r.status_code == 422


class TestCsvExportHelpers:
    def test_events_to_csv_shape(self, sample_events):
        from api.main import _events_to_csv
        out = _events_to_csv(sample_events)
        lines = out.strip().splitlines()
        assert len(lines) == 1 + len(sample_events)   # header + rows
        header = lines[0]
        for col in ("clip_id", "alert_stage", "alert_score", "caption", "tags"):
            assert col in header

    def test_events_to_csv_strips_newlines_in_captions(self):
        from api.main import _events_to_csv
        msg = "two\npeople\nwalking"
        e = [{"clip_id": "c", "caption": msg, "tags": []}]
        out = _events_to_csv(e)
        # Caption value must not contain raw newlines (would corrupt the row)
        # We replace them with spaces in the helper.
        body = out.splitlines()[1]
        assert "two people walking" in body

    def test_events_to_csv_handles_missing_keys(self):
        from api.main import _events_to_csv
        # An event with no event/alert/detections sub-dicts at all
        out = _events_to_csv([{"clip_id": "x"}])
        assert out.count("\n") == 2  # header + 1 row + trailing newline

    def test_events_to_csv_handles_none_nested(self):
        from api.main import _events_to_csv
        # Explicitly-None nested fields used to break .get() chains
        e = [{"clip_id": "x", "event": None, "alert": None, "detections": None, "tags": None}]
        out = _events_to_csv(e)
        assert "x," in out


class TestMetricsEndpoint:
    def test_metrics_emits_prometheus_text(self, client: TestClient):
        r = client.get("/metrics")
        assert r.status_code == 200
        body = r.text
        # Standard Prometheus exposition format markers
        assert "# HELP" in body
        assert "# TYPE" in body
        # Our custom metrics show up
        assert "http_requests_total" in body
        assert "vigilant_uploads_total" in body
        assert "vigilant_alerts_emitted_total" in body

    def test_metrics_is_unauthenticated(self, client: TestClient, monkeypatch):
        """Even when VIGILANT_API_KEY is set, /metrics stays public (it's
        in _PUBLIC_PATH_PREFIXES). Otherwise scrapers couldn't poll."""
        monkeypatch.setenv("VIGILANT_API_KEY", "topsecret")
        from services.config import reload_settings
        reload_settings()
        r = client.get("/metrics")
        assert r.status_code == 200

    def test_request_id_header_round_trips(self, client: TestClient):
        """Client-supplied X-Request-ID echoes back; if absent we generate one."""
        r = client.get("/api/health", headers={"X-Request-ID": "deadbeef"})
        assert r.headers.get("X-Request-ID") == "deadbeef"

        r2 = client.get("/api/health")
        rid = r2.headers.get("X-Request-ID")
        assert rid and len(rid) >= 8

    def test_chat_counter_increments(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ):
        """Hit /api/chat with the heavy parts (CLIP + Gemini) stubbed and
        observe the counter delta in /metrics."""
        import services.clip_search as cs
        import services.gemini_synthesis as gs
        import services.db as db
        monkeypatch.setattr(cs, "hybrid_search", lambda **k: [])
        monkeypatch.setattr(gs, "chat_answer", lambda **k: "stubbed answer")
        monkeypatch.setattr(db, "get_video_summary", lambda _: None)
        monkeypatch.setattr(db, "save_chat_message", lambda *a, **k: 1)

        # Read counter value before
        from services.metrics import CHAT_REQUESTS
        before = CHAT_REQUESTS.labels(mode="sync")._value.get()
        r = client.post("/api/chat", json={"query": "test", "video_id": None})
        assert r.status_code == 200
        after = CHAT_REQUESTS.labels(mode="sync")._value.get()
        assert after == before + 1


class TestDeleteVideoEndpoint:
    def test_returns_404_for_missing_video(self, client: TestClient):
        r = client.delete("/api/videos/never_uploaded")
        assert r.status_code == 404

    def test_succeeds_with_minimal_data(
        self, client: TestClient, sample_events, monkeypatch: pytest.MonkeyPatch
    ):
        # Seed DB
        from services import db
        db.insert_video("delete_me_mp4", "delete_me.mp4", 40.0, 3, 2, 1.0, "L4")
        db.insert_events("delete_me_mp4", sample_events)

        # Stub out VectorAI + Supermemory so the test stays hermetic
        import services.vectordb as vdb
        import services.supermemory_client as sm
        monkeypatch.setattr(vdb, "delete_clips", lambda ids: len(ids))
        monkeypatch.setattr(sm, "delete_video_intelligence", lambda _: {"ok": True, "stubbed": True})

        r = client.delete("/api/videos/delete_me_mp4")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["video_id"] == "delete_me_mp4"
        assert body["sqlite"]["events"] == 3
        assert body["sqlite"]["videos"] == 1
        assert body["vectorai"]["attempted"] == 3
        assert body["vectorai"]["deleted"] == 3
        assert body["supermemory"]["stubbed"] is True

        # And the rows are really gone
        assert db.get_events(video_id="delete_me_mp4") == []

    def test_succeeds_when_vectorai_is_down(
        self, client: TestClient, sample_events, monkeypatch: pytest.MonkeyPatch
    ):
        """If VectorAI raises, the SQLite delete still completes."""
        from services import db
        db.insert_video("downvid_mp4", "downvid.mp4", 40.0, 3, 0, 1.0, "L4")
        db.insert_events("downvid_mp4", sample_events)

        import services.vectordb as vdb
        import services.supermemory_client as sm
        def _boom(*a, **kw):
            raise RuntimeError("cortex unreachable")
        monkeypatch.setattr(vdb, "delete_clips", _boom)
        monkeypatch.setattr(sm, "delete_video_intelligence", lambda _: {"ok": True})

        r = client.delete("/api/videos/downvid_mp4")
        assert r.status_code == 200
        # SQLite cleaned, VectorAI count = 0 (failure tolerated)
        assert r.json()["sqlite"]["videos"] == 1
        assert r.json()["vectorai"]["deleted"] == 0
        assert db.get_events(video_id="downvid_mp4") == []
