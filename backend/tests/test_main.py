"""Tests for api/main.py — pure helpers + FastAPI TestClient on safe routes."""
from __future__ import annotations

import os
from typing import Dict

import pytest
from fastapi.testclient import TestClient

from api.main import _safe_filename, _set_job, _jobs, app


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

class TestJobsDictEviction:
    def setup_method(self):
        _jobs.clear()

    def test_basic_set_and_evict_when_over_cap(self, monkeypatch: pytest.MonkeyPatch):
        from services.config import settings
        monkeypatch.setattr(settings, "max_jobs_in_memory", 3)

        _set_job("a", {"status": "queued"})
        _set_job("b", {"status": "queued"})
        _set_job("c", {"status": "done"})
        _set_job("d", {"status": "queued"})  # forces eviction
        # The 'done' entry 'c' should be evicted first
        assert "c" not in _jobs
        assert len(_jobs) <= 3

    def test_prefers_terminal_jobs_for_eviction(self, monkeypatch):
        from services.config import settings
        monkeypatch.setattr(settings, "max_jobs_in_memory", 2)

        _set_job("a", {"status": "queued"})       # active
        _set_job("b", {"status": "error"})        # terminal
        _set_job("c", {"status": "queued"})       # should evict 'b', not 'a'
        assert "b" not in _jobs
        assert "a" in _jobs
        assert "c" in _jobs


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
