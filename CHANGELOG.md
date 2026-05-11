# Changelog

All notable changes to Vigilant AI. Format loosely follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased] — `harden-prod` branch

Two production-hardening passes on top of the HackIllinois 2026 release.

### Added

#### Tests, CI, and deployment
- pytest suite (~90 tests) with hypothesis property tests; pytest-cov reports
- vitest frontend tests for `api.ts` helpers
- GitHub Actions CI: ruff, mypy, pytest, npm lint/build/test, docker build (no push)
- Backend Dockerfile (multi-stage, non-root user, `tini`, HEALTHCHECK on `/api/health/live`)
- `.dockerignore` keeps the build context small
- `pyproject.toml` consolidating pytest, ruff, mypy config
- ARCHITECTURE.md, DEPLOYMENT.md, ROADMAP.md, CHANGELOG.md

#### Observability
- `services/logger.py` — structured logger with `LOG_FORMAT=json|text`
- `services/tracing.py` — OpenTelemetry FastAPI + httpx auto-instrumentation
  (no-op unless `OTEL_EXPORTER_OTLP_ENDPOINT` is set)
- `services/metrics.py` — Prometheus counters + histograms; `/metrics` endpoint
- `RequestObservabilityMiddleware` adds `X-Request-ID`, request timing,
  one-line-per-request structured log

#### Security & limits
- `api/deps.py:require_api_key` — optional auth via `VIGILANT_API_KEY`;
  no-ops in dev, enforces `X-API-Key` with constant-time compare in prod
- Per-IP rate limiting via slowapi
- Path-traversal-safe upload filenames
- Health probes: `/api/health/live` (k8s liveness) + `/api/health/ready`
  (probes SQLite, Gemini, VectorAI, Supermemory)

#### Resilience
- `services/timeouts.with_deadline()` wraps sync Gemini + Cortex SDK calls
- Graceful degradation when CLIP deps, VectorAI, or Supermemory are unavailable
- `_jobs` LRU eviction (cap 200, prefers terminal-status entries first)

#### Configuration
- `services/config.py` (pydantic-settings) centralizes env vars; `.env.example`
  documents each one
- `MODAL_GPU_TYPE` env var — defaults to L4 (24 GB, cheapest) for dev cost
- `LOG_LEVEL`, `LOG_FORMAT`, `CORS_ALLOW_ORIGINS`, `RATE_LIMIT_PER_MIN`, etc.

#### New product features
- `GET /api/clips/{id}/similar` — CLIP cosine KNN across all videos (or
  scoped to one) with `cross_video` query param
- `GET /api/videos/{id}/events.csv` and `/alerts.csv` — analyst-ready exports
- `DELETE /api/videos/{id}` — hard-delete from SQLite + VectorAI + Supermemory
- Frontend: similar-clips modal (with scope toggle), CSV download buttons,
  delete UI with confirmation, toast notifications, skeleton loaders for
  long-loading tabs

### Fixed

- `services/vectordb`: replaced `hash()` (non-deterministic across processes)
  with CRC32 for VectorAI primary keys — re-ingesting now upserts instead
  of duplicating, and `search_similar_to_event` correctly retrieves vectors
  stored in a previous process
- `services/db`: `DB_PATH` is now an absolute path; previously the relative
  path silently created a new DB whenever the server was launched from a
  different working directory
- `services/ingest` + `vectordb`: lower-cased `video_id` to match the
  normalization in `api/main.py` — case-sensitive filenames no longer break
  per-video search
- `services/vectordb`: filter on `event_label` (the field actually written
  to the payload) instead of the non-existent `events_json`
- `services/clip_search`: thread-safe CLIP model loading (double-checked lock)
- `services/supermemory_client`: close SQLite connections via context manager
- `services/gemini_synthesis`: `asyncio.get_running_loop()` instead of the
  deprecated `get_event_loop()`
- All `datetime.utcnow()` calls (deprecated in 3.12+) → timezone-aware
  `datetime.now(timezone.utc)` preserving the `Z` suffix
- `api/main`: migrated from deprecated `@app.on_event("startup")` to the
  `lifespan` async context manager
- `workers/pipeline`: duplicate `"riot"` key in the threat-keyword dict was
  silently overriding the violence classification with `crowd` — first
  definition (violence) now wins
- Dockerfile: `chown /app` before `USER app` so non-root user can write to
  upload + results dirs
- Path-traversal sanitization on `/api/upload` filenames

### Changed

- ~90 ad-hoc `print()` calls converted to `logger.*` with appropriate levels
- Default Modal GPU tier `A100` → `L4` (still env-overridable)
- README rewritten with new badges, deeper docs links, full endpoint table

### Cherry-picked from team branches

- Gemini SDK fallback: works with both `google-genai` and the legacy
  `google-generativeai`
- CLIP deps gracefully missing: `_load_clip` raises a typed `RuntimeError`
  the rest of the code can detect
- Qwen2.5-VL-7B loader falls back to HF Hub if the local Modal Volume
  snapshot is absent

## [Initial Hackathon Release] — 2026-03

Original "Final Version" at HackIllinois 2026. See the README for the
feature set delivered at the hackathon.
