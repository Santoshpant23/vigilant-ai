"""
Vigilant-AI — FastAPI Dependencies
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Reusable FastAPI dependencies — auth, rate limiting.

Auth design:
  - If VIGILANT_API_KEY is unset → no auth (dev/demo mode).
  - If set → every /api/* call (except /api/health*) must pass it via X-API-Key.
  - Constant-time comparison via secrets.compare_digest (avoids timing oracle).

This keeps the project frictionless for hackathon/dev runs while making
production hardening a single env-var flip.
"""

from __future__ import annotations

import secrets
from typing import Optional

from fastapi import HTTPException, Request, status
from slowapi import Limiter
from slowapi.util import get_remote_address

from services.config import settings


# ─── Rate Limiter ───────────────────────────────────────────────────────────
# Per-IP limiter. Attached to the FastAPI app in main.py and applied to
# mutating routes via @limiter.limit("N/minute").
limiter = Limiter(
    key_func=get_remote_address,
    default_limits=[f"{settings.rate_limit_per_min}/minute"],
)


# ─── API key auth ───────────────────────────────────────────────────────────

_PUBLIC_PATH_PREFIXES = ("/api/health", "/metrics", "/docs", "/redoc", "/openapi.json")


def require_api_key(request: Request) -> None:
    """FastAPI dependency. No-op if no key configured or path is public;
    otherwise enforces X-API-Key header match."""
    if any(request.url.path.startswith(p) for p in _PUBLIC_PATH_PREFIXES):
        return
    expected = settings.vigilant_api_key
    if not expected:
        return  # auth disabled — dev mode

    provided = request.headers.get("X-API-Key", "") or request.headers.get("x-api-key", "")
    if not provided or not secrets.compare_digest(provided, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing API key",
            headers={"WWW-Authenticate": "X-API-Key"},
        )


def get_client_id(request: Request) -> str:
    """Best-effort client identifier for logging. Uses X-Forwarded-For if
    behind a proxy, falls back to direct address."""
    fwd = request.headers.get("x-forwarded-for")
    if fwd:
        return fwd.split(",")[0].strip()
    client = request.client
    return client.host if client else "unknown"
