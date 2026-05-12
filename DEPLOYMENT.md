# Vigilant AI — Deployment Guide

## Quick start (local dev)

```bash
# 1. Modal pipeline (one-time)
pip install modal && modal setup
modal deploy backend/workers/inference.py

# 2. Actian VectorAI in Docker
cd actian-vectorAI-db-beta && docker compose up -d

# 3. Backend
cd backend
python -m venv .venv
source .venv/Scripts/activate     # Windows
# source .venv/bin/activate        # macOS/Linux
pip install -r requirements.txt
pip install -e ".[dev]"            # for ruff/mypy/pytest
cp .env.example .env               # then edit with your keys
uvicorn api.main:app --reload --port 8000

# 4. Frontend
cd ../vigilant-ai
npm install
npm run dev                        # http://localhost:5173
```

## Environment variables

All backend config is centralized in `services/config.py` (pydantic-settings). The `.env` file in `backend/` is loaded automatically.

| Variable | Default | Required | Description |
|---|---|---|---|
| `GEMINI_API_KEY` | — | yes | Google Gemini key (synthesis + vision + chat) |
| `SUPERMEMORY_API_KEY` | — | optional | Starts with `sm_`. Without it, the system uses local SQLite fallback. |
| `VECTORDB_HOST` | `localhost:50051` | no | Actian Cortex gRPC endpoint |
| `SUPERMEMORY_BASE_URL` | `https://api.supermemory.ai` | no | |
| `MAX_UPLOAD_MB` | `5120` | no | Cap per upload |
| `MAX_JOBS_IN_MEMORY` | `200` | no | LRU cap on in-memory `_jobs` dict |
| `ALERT_B_THRESHOLD` | `0.45` | no | |
| `ALERT_C_THRESHOLD` | `0.70` | no | |
| `CORS_ALLOW_ORIGINS` | `*` | no | Comma-separated. Use explicit list in prod. |
| `VIGILANT_API_KEY` | unset | no | If set, every `/api/*` route (except `/api/health*`, `/docs`) requires `X-API-Key`. |
| `RATE_LIMIT_PER_MIN` | `60` | no | Per-IP request budget for mutating endpoints |
| `LOG_LEVEL` | `INFO` | no | DEBUG/INFO/WARNING/ERROR |
| `LOG_FORMAT` | `text` | no | `json` for prod log aggregation |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | unset | no | OTLP HTTP endpoint; unset = no tracing |
| `OTEL_SERVICE_NAME` | `vigilant-ai-backend` | no | |

## Health probes

| Endpoint | Purpose | Status |
|---|---|---|
| `GET /api/health` | Smoke check | always 200 |
| `GET /api/health/live` | k8s liveness | always 200 if process is alive |
| `GET /api/health/ready` | k8s readiness | 200 if SQLite + Gemini key reachable; 503 otherwise. Body lists per-dep status. |

All three are rate-limit-exempt and bypass API-key auth.

## Docker

```bash
cd backend
docker build -t vigilant-ai-backend:latest .

docker run --rm -p 8000:8000 \
  -e GEMINI_API_KEY=... \
  -e SUPERMEMORY_API_KEY=sm_... \
  -e VECTORDB_HOST=host.docker.internal:50051 \
  -e LOG_FORMAT=json \
  vigilant-ai-backend:latest
```

The Dockerfile uses a non-root user (uid 1001) and `tini` as PID 1 for proper signal forwarding. `HEALTHCHECK` curls `/api/health/live` every 30s.

## Kubernetes (minimal example)

```yaml
apiVersion: apps/v1
kind: Deployment
metadata: { name: vigilant-ai }
spec:
  replicas: 2
  selector: { matchLabels: { app: vigilant-ai } }
  template:
    metadata: { labels: { app: vigilant-ai } }
    spec:
      containers:
        - name: api
          image: vigilant-ai-backend:latest
          ports: [{ containerPort: 8000 }]
          env:
            - { name: LOG_FORMAT, value: json }
            - { name: CORS_ALLOW_ORIGINS, value: "https://yourapp.example.com" }
            - name: GEMINI_API_KEY
              valueFrom: { secretKeyRef: { name: vigilant-secrets, key: gemini } }
            - name: VIGILANT_API_KEY
              valueFrom: { secretKeyRef: { name: vigilant-secrets, key: api-key } }
          livenessProbe:
            httpGet: { path: /api/health/live, port: 8000 }
            initialDelaySeconds: 5
            periodSeconds: 10
          readinessProbe:
            httpGet: { path: /api/health/ready, port: 8000 }
            initialDelaySeconds: 10
            periodSeconds: 15
          resources:
            requests: { cpu: 500m, memory: 1Gi }
            limits:   { cpu: 2, memory: 3Gi }
```

For production you'd also want:
- `HorizontalPodAutoscaler` keyed on CPU + a custom queue-depth metric
- `PersistentVolumeClaim` for uploads (or migrate to S3 — see ROADMAP)
- `NetworkPolicy` restricting egress to known APIs

## Observability

### Logs

`LOG_FORMAT=json` produces one structured JSON object per line. Easy to ship to Loki, CloudWatch, Datadog, etc. without parsing.

### Tracing

Set `OTEL_EXPORTER_OTLP_ENDPOINT` to enable distributed tracing. Auto-instrumentation covers FastAPI + httpx; custom spans wrap `clip.search.hybrid` and `gemini.synthesize`.

Local dev with Jaeger:

```bash
docker run -d -p 16686:16686 -p 4318:4318 jaegertracing/all-in-one:latest
OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318/v1/traces uvicorn api.main:app --reload
# Then open http://localhost:16686 to browse traces.
```

## Testing & CI

```bash
# Backend
cd backend && pytest -q                              # 76 tests
ruff check .                                         # lint
mypy services api                                    # type-check

# Frontend
cd vigilant-ai && npm run test && npm run build && npm run lint
```

Run the above locally before each push. CI hookup (GitHub Actions) is deferred — easy to add later through the GitHub web UI when needed.

## Modal deployment

The GPU pipeline lives at `backend/workers/inference.py`. Deploy once:

```bash
cd backend
modal deploy workers/inference.py
```

Modal billed-per-second. The container holds three models (~19 GB VRAM on an A100); idle = no spend. Pre-download weights once with:

```bash
modal run workers/inference.py::download_models
```

## Security checklist for prod

- [ ] Set `VIGILANT_API_KEY` to a strong random value (rotate quarterly).
- [ ] Replace `CORS_ALLOW_ORIGINS=*` with an explicit allowlist.
- [ ] Run behind a reverse proxy (nginx/Caddy/Cloudflare) that terminates TLS and forwards `X-Forwarded-For`.
- [ ] Don't expose `/docs` or `/openapi.json` publicly — gate at the proxy.
- [ ] Mount `.env` from a secret manager (Vault, AWS Secrets Manager, k8s `Secret`), never bake it into the image.
- [ ] Restrict egress on the pod to only the API endpoints we call (Modal, Gemini, Supermemory, Actian).
- [ ] Set `LOG_FORMAT=json` and ship logs to a SIEM with retention.
- [ ] Audit `uploads/` lifecycle — set a TTL or move to S3 with object-level retention.
- [ ] Backup `vigilant.db` (or migrate to Postgres — see ROADMAP).
