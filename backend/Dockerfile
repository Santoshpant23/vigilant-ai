# syntax=docker/dockerfile:1.7

# ─── Stage 1: deps ──────────────────────────────────────────────────────────
# Separate stage so changes to source code don't bust the pip cache.
FROM python:3.11-slim AS deps

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# System libs needed by OpenCV / Pillow / ffmpeg-based tooling that Modal
# would normally bring in. ffmpeg gives us the codecs we need to probe video
# files locally if anything ever runs outside Modal.
RUN apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg libsm6 libxext6 libglib2.0-0 curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt ./
RUN pip install -r requirements.txt


# ─── Stage 2: runtime ───────────────────────────────────────────────────────
FROM python:3.11-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    LOG_FORMAT=json \
    PORT=8000

RUN apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg libsm6 libxext6 libglib2.0-0 curl tini \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 1001 app

# Bring over the installed Python packages and their binaries.
COPY --from=deps /usr/local/lib/python3.11/site-packages /usr/local/lib/python3.11/site-packages
COPY --from=deps /usr/local/bin/ /usr/local/bin/

WORKDIR /app

# Create writable runtime dirs as root, hand them to the non-root user.
RUN mkdir -p /app/uploads /app/results && chown -R app:app /app

# Source last so deps stage stays cached on code-only changes.
COPY --chown=app:app api/ ./api/
COPY --chown=app:app services/ ./services/
COPY --chown=app:app workers/ ./workers/
COPY --chown=app:app pyproject.toml requirements.txt ./

USER app

EXPOSE 8000

# tini reaps zombies and forwards SIGTERM properly to uvicorn so graceful
# shutdown actually drains in-flight requests.
ENTRYPOINT ["tini", "--"]

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD curl -fsS http://localhost:8000/api/health/live || exit 1

CMD ["uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
