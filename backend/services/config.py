"""
Vigilant-AI — Application Settings
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Centralized, env-driven configuration via pydantic-settings.

Why: previously, deployment-specific values were hardcoded (`VECTORDB_HOST =
"localhost:50051"`, `MAX_UPLOAD_MB = 5120`). Moving them to env vars lets the
same image run in dev, staging, and prod without code changes.

Usage:
    from services.config import settings
    client = httpx.Client(base_url=settings.supermemory_base_url)

All values are loaded once at module import time from process env + an
optional `.env` file in the backend/ directory. Mutation is discouraged.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import List, Optional

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


_BACKEND_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """All runtime configuration. Add fields here, not scattered globals."""

    # ─── External services ───────────────────────────────────────────────────
    vectordb_host: str = Field(
        default="localhost:50051",
        description="Actian VectorAI gRPC endpoint (host:port).",
    )
    supermemory_base_url: str = Field(
        default="https://api.supermemory.ai",
        description="Supermemory REST API base URL.",
    )
    supermemory_api_key: str = Field(
        default="",
        description="Supermemory API key. Must start with 'sm_' to be considered configured.",
    )
    gemini_api_key: str = Field(
        default="",
        description="Google Gemini API key.",
    )

    # ─── Upload limits ───────────────────────────────────────────────────────
    max_upload_mb: int = Field(default=5120, description="Max upload size in MB.")
    max_jobs_in_memory: int = Field(
        default=200,
        description="Cap on the in-memory _jobs LRU dict.",
    )

    # ─── Alert thresholds (Phase B/C scoring) ────────────────────────────────
    alert_b_threshold: float = Field(default=0.45, ge=0, le=1)
    alert_c_threshold: float = Field(default=0.70, ge=0, le=1)

    # ─── Modal GPU ───────────────────────────────────────────────────────────
    modal_gpu_type: str = Field(
        default="L4",
        description="Modal GPU class. L4 (24GB, cheapest), A10G, A100, A100-80GB.",
    )

    # ─── CORS + auth ─────────────────────────────────────────────────────────
    cors_allow_origins: str = Field(
        default="*",
        description="Comma-separated origins. '*' for dev, explicit list for prod.",
    )
    vigilant_api_key: Optional[str] = Field(
        default=None,
        description="If set, every /api/* call (except /api/health) must pass it via X-API-Key.",
    )

    # ─── Rate limiting ───────────────────────────────────────────────────────
    rate_limit_per_min: int = Field(
        default=60,
        description="Per-IP request budget per minute for mutating endpoints.",
    )

    # ─── Observability ───────────────────────────────────────────────────────
    otel_exporter_otlp_endpoint: Optional[str] = Field(
        default=None,
        description="If set, traces export to this OTLP HTTP endpoint. Unset = no-op tracer.",
    )
    otel_service_name: str = Field(default="vigilant-ai-backend")

    # ─── Misc ────────────────────────────────────────────────────────────────
    upload_dir: Path = Field(default=_BACKEND_DIR / "uploads")
    results_dir: Path = Field(default=_BACKEND_DIR / "results")

    model_config = SettingsConfigDict(
        env_file=str(_BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    def cors_origins_list(self) -> List[str]:
        raw = (self.cors_allow_origins or "*").strip()
        if raw == "*":
            return ["*"]
        return [o.strip() for o in raw.split(",") if o.strip()]

    def supermemory_configured(self) -> bool:
        return bool(self.supermemory_api_key and self.supermemory_api_key.startswith("sm_"))


@lru_cache(maxsize=1)
def _build_settings() -> Settings:
    return Settings()


# Singleton — import this instead of constructing Settings() yourself.
settings: Settings = _build_settings()


def reload_settings() -> Settings:
    """Force re-read from env. Mainly for tests."""
    global settings
    _build_settings.cache_clear()
    settings = _build_settings()
    return settings
