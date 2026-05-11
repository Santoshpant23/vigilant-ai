"""Tests for services/supermemory_client.py — response parsing + config."""
from __future__ import annotations

from services.supermemory_client import _extract_memories


class TestExtractMemories:
    def test_memory_key(self):
        data = {"results": [{"memory": "txt", "similarity": 0.9, "metadata": {"v": 1}}]}
        out = _extract_memories(data)
        assert out == [{"content": "txt", "score": 0.9, "metadata": {"v": 1}}]

    def test_chunk_key(self):
        data = {"results": [{"chunk": "txt", "similarity": 0.5}]}
        out = _extract_memories(data)
        assert out[0]["content"] == "txt"
        assert out[0]["score"] == 0.5

    def test_content_fallback(self):
        # Old shape
        data = {"results": [{"content": "txt", "score": 0.3}]}
        out = _extract_memories(data)
        assert out[0]["content"] == "txt"

    def test_text_fallback(self):
        data = {"results": [{"text": "txt"}]}
        out = _extract_memories(data)
        assert out[0]["content"] == "txt"

    def test_empty_results(self):
        assert _extract_memories({"results": []}) == []
        assert _extract_memories({}) == []
        assert _extract_memories({"results": None}) == []

    def test_metadata_normalized_to_dict(self):
        data = {"results": [{"memory": "x", "metadata": None}]}
        out = _extract_memories(data)
        assert out[0]["metadata"] == {}


class TestIsConfigured:
    def test_no_key(self, monkeypatch):
        monkeypatch.setenv("SUPERMEMORY_API_KEY", "")
        from services.config import reload_settings
        reload_settings()
        # After reload, _is_configured should reflect new settings.
        # But supermemory_client imports settings at module load — singleton
        # state. Use config directly.
        from services.config import settings
        assert not settings.supermemory_configured()

    def test_wrong_prefix(self, monkeypatch):
        monkeypatch.setenv("SUPERMEMORY_API_KEY", "wrongprefix_abc123")
        from services.config import reload_settings
        s = reload_settings()
        assert not s.supermemory_configured()

    def test_valid_prefix(self, monkeypatch):
        monkeypatch.setenv("SUPERMEMORY_API_KEY", "sm_realkey")
        from services.config import reload_settings
        s = reload_settings()
        assert s.supermemory_configured()
