"""Shared pytest fixtures.

We aggressively monkeypatch DB_PATH to an isolated tmp file per session so
tests never touch backend/vigilant.db.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Iterator, List, Dict, Any

import pytest

# Make `import services...` and `import api...` work even when pytest is
# invoked from project root rather than backend/.
_BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))


@pytest.fixture(scope="session", autouse=True)
def _isolate_db(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    """Point services.db.DB_PATH at a tmp file so tests never write to the
    real vigilant.db. Autouse so every test sees the isolation."""
    from services import db as _db
    tmp_db = tmp_path_factory.mktemp("vigilant-test") / "vigilant.db"
    _db.DB_PATH = tmp_db
    _db.init_db()
    yield tmp_db


@pytest.fixture
def fresh_db(tmp_path: Path) -> Iterator[Path]:
    """A per-test DB. Use this when a test needs a clean slate (no leftover
    rows from earlier tests in the same module)."""
    from services import db as _db
    original = _db.DB_PATH
    _db.DB_PATH = tmp_path / "vigilant-fresh.db"
    _db.init_db()
    try:
        yield _db.DB_PATH
    finally:
        _db.DB_PATH = original


# ─── Sample event fixture ────────────────────────────────────────────────────

@pytest.fixture
def sample_event() -> Dict[str, Any]:
    """A minimal-but-valid event dict matching the shape Modal produces."""
    return {
        "clip_id":      "c00_w0003",
        "video_source": "test.mp4",
        "chunk_index":  0,
        "window_index": 3,
        "start":        24.0,
        "end":          34.0,
        "duration":     10.0,
        "caption":      "two people standing near a doorway",
        "time": {
            "start_ms": 24000,
            "end_ms":   34000,
            "duration_ms": 10000,
        },
        "event": {
            "label": "physical_altercation",
            "confidence": 0.82,
        },
        "alert": {
            "stage": "C",
            "score": 0.91,
            "reason": "high motion + close contact",
        },
        "detections": {
            "people_count":  2,
            "vehicle_count": 0,
            "peak_motion":   0.45,
            "mean_motion":   0.21,
            "contact_score": 0.7,
        },
        "evidence": {
            "vlm_flags": {"fighting": True},
        },
        "hypotheses": [
            {"label": "physical_altercation", "confidence": 0.82},
            {"label": "aggressive_behavior",  "confidence": 0.55},
        ],
        "tags": ["fight", "alert"],
        "track_count": 2,
        "tracks": [],
        "processed_at": "2026-05-11T10:00:00Z",
    }


@pytest.fixture
def sample_events(sample_event: Dict[str, Any]) -> List[Dict[str, Any]]:
    """A list of three events spanning a small timeline."""
    e1 = {**sample_event, "clip_id": "c00_w0001", "start": 0.0, "end": 10.0,
          "alert": {"stage": "none", "score": 0.1, "reason": ""},
          "event": {"label": "person_walking", "confidence": 0.6}}
    e2 = {**sample_event, "clip_id": "c00_w0002", "start": 10.0, "end": 20.0,
          "alert": {"stage": "A", "score": 0.45, "reason": "motion"},
          "event": {"label": "loitering", "confidence": 0.7}}
    e3 = {**sample_event, "clip_id": "c00_w0003", "start": 24.0, "end": 34.0}
    return [e1, e2, e3]
