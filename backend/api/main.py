"""
Sentinel-Stream — FastAPI Backend
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
REST API for the React frontend. Handles:
  - Video upload → Modal pipeline → Gemini synthesis → ingest
  - Per-video events, alerts, summaries
  - RAG-powered chat (Gemini answers + CLIP search)
  - Persistent chat history
  - Dashboard stats & insights

IMPORTANT: Before uploading, deploy the Modal app once:
    modal deploy workers/inference.py

Run locally:
    uvicorn api.main:app --reload --port 8000
"""

from __future__ import annotations
import os
import json
import time
import math
import traceback
import re
from services.logger import get_logger

logger = get_logger(__name__)

# Load .env from backend/ directory before anything else reads os.environ
try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(os.path.dirname(__file__), "..", ".env"))
except ImportError:
    pass
from pathlib import Path
from contextlib import asynccontextmanager
import uuid
from fastapi import FastAPI, Query, HTTPException, UploadFile, File, BackgroundTasks, Depends, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse, Response
from pydantic import BaseModel
from typing import List, Dict, Any, Optional, AsyncIterator
from starlette.middleware.base import BaseHTTPMiddleware
from slowapi.errors import RateLimitExceeded
from slowapi import _rate_limit_exceeded_handler
from slowapi.middleware import SlowAPIMiddleware

from services.config import settings
from services import metrics as _metrics
from api.deps import limiter, require_api_key


# ─── Request observability middleware ───────────────────────────────────────
class RequestObservabilityMiddleware(BaseHTTPMiddleware):
    """Per-request bookkeeping:
      • Generates (or preserves) an X-Request-ID and echoes it back to the
        client so they can correlate with logs.
      • Times the full request and records http_request_duration_seconds.
      • Increments http_requests_total{method,route,status}.
      • Logs one structured line per request at INFO with the duration."""

    async def dispatch(self, request: Request, call_next):
        import time as _t
        req_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:16]
        # Stash on request.state so handlers can include it in their own logs.
        request.state.request_id = req_id
        start = _t.perf_counter()

        try:
            response = await call_next(request)
            status_code = response.status_code
        except Exception:
            # Re-raise after recording — FastAPI's own exception handler will
            # turn this into a 500.
            elapsed = _t.perf_counter() - start
            _metrics.HTTP_REQUESTS.labels(
                method=request.method, route=request.url.path, status="500"
            ).inc()
            _metrics.HTTP_DURATION.labels(
                method=request.method, route=request.url.path
            ).observe(elapsed)
            raise

        elapsed = _t.perf_counter() - start
        response.headers["X-Request-ID"] = req_id
        # Bucket the path so we don't blow up cardinality on path params.
        route = request.scope.get("route")
        route_path = getattr(route, "path", request.url.path)
        _metrics.HTTP_REQUESTS.labels(
            method=request.method, route=route_path, status=str(status_code)
        ).inc()
        _metrics.HTTP_DURATION.labels(method=request.method, route=route_path).observe(elapsed)

        # Quiet noisy health probes — they'd dominate logs otherwise.
        if not request.url.path.startswith("/api/health"):
            logger.info(
                "%s %s -> %d in %.3fs",
                request.method, request.url.path, status_code, elapsed,
                extra={"request_id": req_id, "duration_s": round(elapsed, 4)},
            )
        return response


# ─── App Setup ────────────────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Replaces deprecated @app.on_event hooks. Code before `yield` runs on
    startup; after yield runs on shutdown."""
    from services.db import init_db
    from services.tracing import setup_tracing
    init_db()
    UPLOAD_DIR.mkdir(exist_ok=True)
    RESULTS_DIR.mkdir(exist_ok=True)
    setup_tracing(app)  # no-op unless OTEL_EXPORTER_OTLP_ENDPOINT is set

    # Pre-warm CLIP text encoder in background — eliminates ~30s cold start on first chat
    import threading
    def _warm_clip():
        try:
            from services.clip_search import encode_text
            encode_text("security camera footage person walking")
            logger.info("CLIP text encoder pre-warmed")
        except Exception as e:
            logger.warning("CLIP warmup failed: %s", e)
    threading.Thread(target=_warm_clip, daemon=True).start()

    yield


app = FastAPI(
    title="Sentinel-Stream API",
    description="AI Video Surveillance Backend — Upload, Analyze, Search",
    version="2.0.0",
    dependencies=[Depends(require_api_key)],
    lifespan=lifespan,
)

# Rate limiting (per-IP). The dependency skips /api/health* and docs paths
# internally, so they're always available.
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
app.add_middleware(SlowAPIMiddleware)

# Observability middleware runs OUTERMOST so it sees the actual response status
# (incl. rate-limit 429s and auth 401s). Starlette runs middlewares in
# reverse-add order, so this one needs to be added last.
app.add_middleware(CORSMiddleware,
    allow_origins=settings.cors_origins_list(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(RequestObservabilityMiddleware)

UPLOAD_DIR = settings.upload_dir
RESULTS_DIR = settings.results_dir


def _set_job(video_id: str, payload: Dict) -> None:
    """Durable job-state write. Backed by the SQLite `jobs` table so progress
    survives a uvicorn restart (previously an in-memory OrderedDict)."""
    from services.db import set_job as _db_set
    _db_set(
        video_id=video_id,
        status=payload.get("status", "queued"),
        progress=int(payload.get("progress", 0) or 0),
        error=payload.get("error"),
        message=payload.get("message"),
    )


def _set_progress(video_id: str, progress: int) -> None:
    """In-place progress bump that preserves status/error/message."""
    from services.db import set_job_progress as _db_progress
    _db_progress(video_id, progress)


_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _safe_filename(name: str) -> str:
    """Strip any path components and reduce to a safe basename. Prevents
    path-traversal via crafted filenames like '../../etc/passwd'."""
    base = os.path.basename(name.replace("\\", "/"))
    base = _SAFE_NAME_RE.sub("_", base).strip("._") or "upload.bin"
    return base[:200]


# ─── Request Models ───────────────────────────────────────────────────────────

class ChatRequest(BaseModel):
    query: str
    video_id: Optional[str] = None
    top_k: int = 10


class MemoryQueryRequest(BaseModel):
    query: str
    video_id: Optional[str] = None


# (Startup logic moved to the `lifespan` async context manager above.)


# ─── Health ───────────────────────────────────────────────────────────────────
# Three endpoints:
#   /api/health        — backwards-compat: short overall status (200)
#   /api/health/live   — k8s liveness probe (always 200 if process is alive)
#   /api/health/ready  — k8s readiness probe (200 only if deps reachable; 503 otherwise)

def _check_sqlite() -> Dict[str, Any]:
    try:
        from services.db import get_conn
        with get_conn() as c:
            c.execute("SELECT 1").fetchone()
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": str(e)[:200]}


def _check_vectorai() -> Dict[str, Any]:
    # Imports are inside so a missing/down cortex doesn't crash import.
    try:
        from cortex import CortexClient
        from services.config import settings as _s
        with CortexClient(_s.vectordb_host) as client:
            version, uptime = client.health_check()
        return {"ok": True, "version": str(version), "uptime_s": round(uptime, 1)}
    except Exception as e:
        return {"ok": False, "error": str(e)[:200]}


def _check_gemini() -> Dict[str, Any]:
    # We don't call the API here (would burn quota on every probe). We just
    # check the key is present and looks plausible.
    key = os.environ.get("GEMINI_API_KEY", "")
    if not key:
        return {"ok": False, "error": "GEMINI_API_KEY not set"}
    return {"ok": True, "key_len": len(key)}


def _check_supermemory() -> Dict[str, Any]:
    if settings.supermemory_configured():
        return {"ok": True, "configured": True}
    # Not configured isn't fatal — Supermemory has a local SQLite fallback.
    return {"ok": True, "configured": False, "note": "optional dependency, fallback active"}


@app.get("/api/health")
@limiter.exempt
def health(request: Request):
    """Overall status — backwards-compatible. Always 200."""
    return {"status": "ok", "service": "sentinel-stream", "version": app.version}


@app.get("/metrics")
@limiter.exempt
def metrics(request: Request):
    """Prometheus text-format scrape endpoint. Exempt from rate limiting and
    API-key auth (via the public-prefix check in api/deps.require_api_key —
    we add /metrics there too)."""
    body, content_type = _metrics.render()
    return Response(content=body, media_type=content_type)


@app.get("/api/health/live")
@limiter.exempt
def health_live(request: Request):
    """k8s liveness — only returns failure if the process is truly broken."""
    return {"status": "ok"}


@app.get("/api/health/ready")
@limiter.exempt
def health_ready(request: Request):
    """k8s readiness — returns 503 if any required dep is unreachable.
    Required: SQLite + Gemini. Optional: VectorAI, Supermemory (degraded mode)."""
    deps = {
        "sqlite":      _check_sqlite(),
        "gemini":      _check_gemini(),
        "vectorai":    _check_vectorai(),
        "supermemory": _check_supermemory(),
    }
    # Required deps for /ready: sqlite + gemini. The other two have fallbacks.
    required_ok = deps["sqlite"]["ok"] and deps["gemini"]["ok"]
    if required_ok:
        return {"status": "ready", "deps": deps}
    raise HTTPException(status_code=503, detail={"status": "not_ready", "deps": deps})


# ─── Upload Pipeline ─────────────────────────────────────────────────────────

def _cleanup(path: str):
    try:
        os.remove(path)
    except Exception:
        pass


def _process_video_background(video_id: str, video_name: str, file_path: str):
    """Background: upload → Modal → ingest (SQLite + VectorAI + Gemini) → cleanup."""
    try:
        import modal

        t_start = time.time()

        # Step 1: Upload to Modal Volume
        _set_job(video_id, {"status": "uploading", "progress": 10, "error": None})
        video_vol = modal.Volume.from_name("vigilant-videos", create_if_missing=True)
        with video_vol.batch_upload(force=True) as batch:
            batch.put_file(file_path, video_name)
        logger.info(f"[upload] '{video_name}' → Modal Volume")

        # Step 2: Call deployed Modal functions
        _set_job(video_id, {"status": "processing", "progress": 25, "error": None})

        get_video_duration = modal.Function.from_name("vigilant-ai", "get_video_duration")
        chunk_and_score = modal.Function.from_name("vigilant-ai", "chunk_and_score")
        FeatureExtractorCls = modal.Cls.from_name("vigilant-ai", "FeatureExtractor")
        extractor = FeatureExtractorCls()

        total_seconds = get_video_duration.remote(video_name)
        logger.info(f"[upload] Duration: {total_seconds:.1f}s")
        _set_progress(video_id, 35)

        num_chunks = max(1, math.ceil(total_seconds / 300.0))
        chunk_args = [
            (video_name, i * 300.0, min((i + 1) * 300.0, total_seconds), i)
            for i in range(num_chunks)
        ]

        _set_progress(video_id, 40)
        t_cpu_start = time.time()
        chunked_results = list(chunk_and_score.map(chunk_args, order_outputs=True))
        cpu_time_s = time.time() - t_cpu_start
        all_subclips = [sc for chunk_scs in chunked_results for sc in chunk_scs]
        logger.info(f"[upload] {len(all_subclips)} sub-clips (CPU phase: {cpu_time_s:.1f}s)")

        _set_progress(video_id, 60)

        if not all_subclips:
            _cleanup(file_path)
            _set_job(video_id, {"status": "done", "progress": 100, "error": None,
                                "message": "No active scenes detected"})
            _metrics.UPLOADS.labels(result="done").inc()
            return

        t_gpu_start = time.time()
        events = list(extractor.extract_from_window.map(all_subclips, order_outputs=False))
        gpu_time_s = time.time() - t_gpu_start
        # Defensive: a failed worker can produce an event without "start". Don't crash the
        # whole upload — sort what we can, treat missing as 0.
        events.sort(key=lambda e: e.get("start", 0) if isinstance(e, dict) else 0)
        logger.info(f"[upload] {len(events)} events (GPU phase: {gpu_time_s:.1f}s)")

        _set_progress(video_id, 75)

        # Step 3: Save results + ingest (SQLite + VectorAI + Gemini)
        alerts = [e for e in events if e["alert"]["stage"] != "none"]
        # Record per-stage alert counts in Prometheus
        for _ev in alerts:
            _stage = _ev["alert"]["stage"]
            if _stage in ("A", "B", "C"):
                _metrics.ALERTS_EMITTED.labels(stage=_stage).inc()
        total_time_s = time.time() - t_start
        events_path = RESULTS_DIR / f"{video_id}_events.json"
        with open(events_path, "w") as f:
            json.dump({
                "video": video_name,
                "duration_s": total_seconds,
                "total_alerts": len(alerts),
                "gpu": settings.modal_gpu_type,
                "chunks": num_chunks,
                "subclips": len(all_subclips),
                "cpu_time_s": round(cpu_time_s, 1),
                "gpu_time_s": round(gpu_time_s, 1),
                "processing_time_s": round(total_time_s, 1),
                "events": events,
            }, f)

        _set_job(video_id, {"status": "analyzing", "progress": 85, "error": None})

        from services.ingest import ingest_results
        ingest_results(str(events_path), delete_json=True)

        _cleanup(file_path)
        _set_job(video_id, {"status": "done", "progress": 100, "error": None})
        _metrics.UPLOADS.labels(result="done").inc()
        logger.info(f"[upload] Complete '{video_name}' in {total_time_s:.1f}s")

    except Exception as e:
        traceback.print_exc()
        _set_job(video_id, {"status": "error", "progress": 0, "error": str(e)})
        _cleanup(file_path)
        _metrics.UPLOADS.labels(result="error").inc()


@app.post("/api/upload")
async def upload_video(background_tasks: BackgroundTasks, file: UploadFile = File(...)):
    if not file.filename:
        raise HTTPException(400, "No file provided")

    # Sanitize: client filenames are untrusted. Without this, '../etc/passwd' would
    # let the upload write outside UPLOAD_DIR.
    video_name = _safe_filename(file.filename)
    video_id = video_name.replace(".", "_").replace(" ", "_").lower()
    file_path = str(UPLOAD_DIR / video_name)

    # Stream to disk in chunks — supports files up to settings.max_upload_mb without OOM
    chunk_size = 4 * 1024 * 1024  # 4 MB chunks
    total_bytes = 0
    with open(file_path, "wb") as f:
        while True:
            chunk = await file.read(chunk_size)
            if not chunk:
                break
            total_bytes += len(chunk)
            size_mb = total_bytes / (1024 * 1024)
            if size_mb > settings.max_upload_mb:
                f.close()
                _cleanup(file_path)
                raise HTTPException(413, f"File too large (max {settings.max_upload_mb}MB)")
            f.write(chunk)

    size_mb = total_bytes / (1024 * 1024)
    _set_job(video_id, {"status": "queued", "progress": 0, "error": None})
    background_tasks.add_task(_process_video_background, video_id, video_name, file_path)
    return {"video_id": video_id, "video_name": video_name, "size_mb": round(size_mb, 1),
            "status": "queued", "message": "Processing started."}


@app.get("/api/upload/status/{video_id}")
def upload_status(video_id: str):
    from services.db import get_job
    job = get_job(video_id)
    if not job:
        return {"video_id": video_id, "status": "unknown"}
    # Keep the legacy response shape: status, progress, error, message.
    return {
        "video_id":   video_id,
        "status":     job["status"],
        "progress":   job["progress"],
        "error":      job["error"],
        "message":    job["message"],
        "updated_at": job["updated_at"],
    }


# ─── Videos ───────────────────────────────────────────────────────────────────

@app.get("/api/videos")
def list_videos():
    from services.db import list_videos as db_list
    return {"videos": db_list()}


@app.get("/api/videos/{video_id}")
def video_info(video_id: str):
    from services.db import list_videos as db_list
    videos = db_list()
    for v in videos:
        if v["id"] == video_id:
            return v
    raise HTTPException(404, f"Video '{video_id}' not found")


@app.delete("/api/videos/{video_id}")
def delete_video(video_id: str):
    """Hard-delete a video and all dependent data.

    Best-effort across three backends: SQLite (authoritative), VectorAI
    (CLIP embeddings), Supermemory (cross-video memory). If VectorAI or
    Supermemory is down, the SQLite delete still succeeds and we report
    what got cleaned. Idempotent — deleting a missing video is a no-op 404.
    """
    from services.db import delete_video as db_delete, get_event_clip_ids, list_videos as db_list

    existing = [v for v in db_list() if v["id"] == video_id]
    if not existing:
        raise HTTPException(404, f"Video '{video_id}' not found")

    # Snapshot clip_ids BEFORE the SQLite delete so we can purge VectorAI.
    clip_ids = get_event_clip_ids(video_id)

    sqlite_counts = db_delete(video_id)
    logger.info("Deleted '%s' from SQLite: %s", video_id, sqlite_counts)

    vectorai_deleted: int = 0
    try:
        from services.vectordb import delete_clips
        vectorai_deleted = delete_clips(clip_ids)
        logger.info("Deleted %d VectorAI entries for '%s'", vectorai_deleted, video_id)
    except Exception as exc:
        logger.warning("VectorAI delete failed for '%s': %s", video_id, exc)

    supermemory_result: Dict[str, Any] = {}
    try:
        from services.supermemory_client import delete_video_intelligence
        supermemory_result = delete_video_intelligence(video_id)
    except Exception as exc:
        logger.warning("Supermemory delete failed for '%s': %s", video_id, exc)
        supermemory_result = {"ok": False, "error": str(exc)[:200]}

    # Drop any persisted job tracking too.
    from services.db import delete_job as _delete_job
    _delete_job(video_id)

    return {
        "video_id":    video_id,
        "sqlite":      sqlite_counts,
        "vectorai":    {"deleted": vectorai_deleted, "attempted": len(clip_ids)},
        "supermemory": supermemory_result,
    }


# ─── Per-Video: Events, Alerts, Summary ───────────────────────────────────────

@app.get("/api/videos/{video_id}/events")
def video_events(video_id: str, limit: int = Query(100, le=500)):
    from services.db import get_events
    events = get_events(video_id=video_id, limit=limit)
    return {"video_id": video_id, "count": len(events), "events": events}


def _events_to_csv(events: List[Dict[str, Any]]) -> str:
    """Render an event list as CSV. Picks flat-friendly columns; nested JSON
    gets stringified into the 'tags' / 'caption' fields only."""
    import csv, io
    cols = [
        "clip_id", "video_source", "start", "end", "duration",
        "event_label", "event_confidence",
        "alert_stage", "alert_score", "alert_reason",
        "people_count", "vehicle_count", "peak_motion", "contact_score",
        "caption", "tags",
    ]
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(cols)
    for e in events:
        ev = e.get("event") or {}
        al = e.get("alert") or {}
        det = e.get("detections") or {}
        tags = e.get("tags") or []
        if not isinstance(ev, dict):  ev = {}
        if not isinstance(al, dict):  al = {}
        if not isinstance(det, dict): det = {}
        w.writerow([
            e.get("clip_id", ""),
            e.get("video_source", ""),
            e.get("start", ""),
            e.get("end", ""),
            e.get("duration", ""),
            ev.get("label", ""),
            ev.get("confidence", ""),
            al.get("stage", "none"),
            al.get("score", ""),
            al.get("reason", ""),
            det.get("people_count", ""),
            det.get("vehicle_count", ""),
            det.get("peak_motion", ""),
            det.get("contact_score", ""),
            (e.get("caption") or "").replace("\n", " ").strip(),
            "|".join(t for t in tags if isinstance(t, str)),
        ])
    return buf.getvalue()


@app.get("/api/videos/{video_id}/events.csv")
def video_events_csv(video_id: str, limit: int = Query(500, le=2000)):
    """Download events as a CSV file. Higher default limit than the JSON
    endpoint (500) — analysts usually want everything for spreadsheet work."""
    from services.db import get_events
    events = get_events(video_id=video_id, limit=limit)
    csv_text = _events_to_csv(events)
    return Response(
        content=csv_text,
        media_type="text/csv",
        headers={
            "Content-Disposition": f"attachment; filename=events_{video_id}.csv",
            "Cache-Control": "no-store",
        },
    )


@app.get("/api/videos/{video_id}/alerts.csv")
def video_alerts_csv(video_id: str, top_k: int = Query(200, le=1000)):
    """Download alerts (Stage A/B/C only) as a CSV file."""
    from services.db import get_alerts
    alerts = get_alerts(video_id=video_id, top_k=top_k)
    csv_text = _events_to_csv(alerts)
    return Response(
        content=csv_text,
        media_type="text/csv",
        headers={
            "Content-Disposition": f"attachment; filename=alerts_{video_id}.csv",
            "Cache-Control": "no-store",
        },
    )


@app.get("/api/videos/{video_id}/alerts")
def video_alerts(video_id: str, top_k: int = Query(50, le=200)):
    from services.db import get_alerts
    alerts = get_alerts(video_id=video_id, top_k=top_k)
    return {"video_id": video_id, "count": len(alerts), "alerts": alerts}


@app.get("/api/videos/{video_id}/summary")
def video_summary(video_id: str):
    from services.db import get_video_summary
    summary = get_video_summary(video_id)
    if not summary:
        return {"video_id": video_id, "summary": None}
    return summary


@app.get("/api/videos/{video_id}/insights")
def video_insights(video_id: str):
    """Chart-ready data: event types, alert distribution, activity timeline."""
    from services.db import get_events, get_alerts
    events = get_events(video_id=video_id, limit=500)
    alerts = get_alerts(video_id=video_id, top_k=100)

    # Event type distribution
    type_counts: Dict[str, int] = {}
    timeline_points = []
    for e in events:
        label = ""
        if isinstance(e.get("event"), dict):
            label = e["event"].get("label", "unknown")
        elif e.get("event_type"):
            label = e["event_type"]
        else:
            label = "unknown"
        type_counts[label] = type_counts.get(label, 0) + 1

        timeline_points.append({
            "start": e.get("start", 0),
            "end": e.get("end", 0),
            "label": label,
            "alert_stage": e.get("alert", {}).get("stage", "none") if isinstance(e.get("alert"), dict) else "none",
            "alert_score": e.get("alert", {}).get("score", 0) if isinstance(e.get("alert"), dict) else 0,
            "people": e.get("detections", {}).get("people_count", 0) if isinstance(e.get("detections"), dict) else 0,
        })

    # Alert stage distribution
    stage_counts = {"none": 0, "A": 0, "B": 0, "C": 0}
    for a in alerts:
        stage = a.get("alert", {}).get("stage", "none") if isinstance(a.get("alert"), dict) else "none"
        stage_counts[stage] = stage_counts.get(stage, 0) + 1

    return {
        "video_id": video_id,
        "event_types": type_counts,
        "alert_stages": stage_counts,
        "timeline": timeline_points,
        "total_events": len(events),
        "total_alerts": len(alerts),
    }


# ─── Chat (RAG-powered with Gemini) ──────────────────────────────────────────

@app.post("/api/chat")
def chat_search(req: ChatRequest):
    """
    RAG chat: retrieve relevant events → Gemini synthesizes conversational answer.
    Also persists chat history per video.
    """
    _metrics.CHAT_REQUESTS.labels(mode="sync").inc()
    from services.clip_search import hybrid_search
    from services.gemini_synthesis import chat_answer
    from services.db import get_video_summary, save_chat_message

    # Step 1: Retrieve relevant events
    relevant = hybrid_search(query=req.query, video_id=req.video_id, top_k=req.top_k)

    # Step 2: Get video summary for context
    summary_text = None
    video_name = ""
    if req.video_id:
        summary = get_video_summary(req.video_id)
        if summary:
            summary_text = summary.get("summary", "")
            video_name = req.video_id

    # Step 3: Gemini RAG answer
    answer = chat_answer(
        query=req.query,
        relevant_events=relevant,
        video_summary=summary_text,
        video_name=video_name,
    )

    # Step 4: Persist chat history
    if req.video_id:
        save_chat_message(req.video_id, "user", req.query)
        save_chat_message(req.video_id, "assistant", answer,
                          results_json=json.dumps([r.get("clip_id", "") for r in relevant[:5]]))

    return {
        "query": req.query,
        "answer": answer,
        "count": len(relevant),
        "results": relevant,
    }


# ─── Streaming Chat (SSE) ────────────────────────────────────────────────────

@app.post("/api/chat/stream")
async def chat_stream(req: ChatRequest):
    """
    Streaming RAG chat via Server-Sent Events.
    Returns text/event-stream with 'data: <chunk>\n\n' format.
    """
    _metrics.CHAT_REQUESTS.labels(mode="stream").inc()
    from services.clip_search import hybrid_search
    from services.gemini_synthesis import chat_answer_stream
    from services.db import get_video_summary, save_chat_message

    relevant = hybrid_search(query=req.query, video_id=req.video_id, top_k=req.top_k)

    summary_text = None
    video_name = ""
    if req.video_id:
        summary = get_video_summary(req.video_id)
        if summary:
            summary_text = summary.get("summary", "")
            video_name = req.video_id

    # Save user message
    if req.video_id:
        save_chat_message(req.video_id, "user", req.query)

    async def event_stream() -> AsyncIterator[str]:
        # Phase 1: emit search results immediately (before Gemini starts)
        # Frontend can render matching clips while waiting for narrative
        results_payload = json.dumps([r.get("clip_id", "") for r in relevant[:5]])
        yield f"event: results\ndata: {json.dumps({'count': len(relevant), 'results': relevant[:8]})}\n\n"

        # Phase 2: stream Gemini narrative token by token
        full_answer: List[str] = []
        async for chunk in chat_answer_stream(
            query=req.query,
            relevant_events=relevant,
            video_summary=summary_text,
            video_name=video_name,
        ):
            full_answer.append(chunk)
            yield f"event: token\ndata: {json.dumps(chunk)}\n\n"

        if req.video_id:
            save_chat_message(req.video_id, "assistant", "".join(full_answer),
                              results_json=results_payload)
        yield "event: done\ndata: {}\n\n"

    return StreamingResponse(event_stream(), media_type="text/event-stream")


# ─── Chat History ─────────────────────────────────────────────────────────────

@app.get("/api/videos/{video_id}/chat")
def chat_history(video_id: str, limit: int = Query(50, le=200)):
    from services.db import get_chat_history
    messages = get_chat_history(video_id, limit=limit)
    return {"video_id": video_id, "messages": messages}


# ─── Events (global) ─────────────────────────────────────────────────────────

@app.get("/api/events")
def list_events(
    video_id: Optional[str] = None,
    limit: int = Query(100, le=500),
    offset: int = 0,
):
    from services.db import get_events
    events = get_events(video_id=video_id, limit=limit, offset=offset)
    return {"count": len(events), "events": events}


@app.get("/api/events/{clip_id}")
def get_event(clip_id: str):
    from services.db import get_event_by_id
    event = get_event_by_id(clip_id)
    if not event:
        raise HTTPException(404, f"Event '{clip_id}' not found")
    return {"event": event}


@app.get("/api/clips/{clip_id}/similar")
def similar_clips(
    clip_id: str,
    top_k: int = Query(10, ge=1, le=50),
    cross_video: bool = Query(True),
):
    """Find clips visually similar to {clip_id}, optionally across all videos.

    Returns the top-k nearest neighbours by CLIP cosine similarity. The
    source clip is excluded from results. If cross_video=false, restricts
    to the same video as the source.
    """
    from services.vectordb import search_similar_to_event
    try:
        matches = search_similar_to_event(
            clip_id=clip_id,
            top_k=top_k,
            cross_video=cross_video,
        )
    except Exception as e:
        logger.warning("similar_clips lookup failed for %s: %s", clip_id, e)
        # Soft-fail: 200 with empty list so the frontend can render "no matches"
        # rather than choke the user with a 500.
        return {"clip_id": clip_id, "count": 0, "matches": [], "error": str(e)[:200]}
    return {
        "clip_id":     clip_id,
        "cross_video": cross_video,
        "count":       len(matches),
        "matches":     matches,
    }


# ─── Alerts (global) ─────────────────────────────────────────────────────────

@app.get("/api/alerts")
def list_alerts(video_id: Optional[str] = None, top_k: int = Query(50, le=200)):
    from services.db import get_alerts
    alerts = get_alerts(video_id=video_id, top_k=top_k)
    return {"count": len(alerts), "alerts": alerts}


# ─── Timeline ────────────────────────────────────────────────────────────────

@app.get("/api/timeline")
def timeline(video_id: Optional[str] = None):
    from services.db import get_timeline
    markers = get_timeline(video_id=video_id)
    return {"count": len(markers), "markers": markers}


# ─── Stats ────────────────────────────────────────────────────────────────────

@app.get("/api/stats")
def stats():
    from services.db import get_stats
    return get_stats()


# ─── Incident Report ─────────────────────────────────────────────────────────

@app.get("/api/videos/{video_id}/report")
def video_report(
    video_id: str,
    as_text: bool = Query(False),
    as_pdf: bool = Query(False),
):
    """
    Generate a consolidated incident report for an entire video.
    Use ?as_pdf=true for a PDF download, ?as_text=true for plain-text.
    """
    from services.db import get_events, get_video_summary
    from services.incident_report import generate_incident_report, report_to_text, report_to_pdf

    events = get_events(video_id=video_id, limit=500)
    if not events:
        raise HTTPException(404, f"No events found for video '{video_id}'")

    synthesis = get_video_summary(video_id) or {}
    video_name = events[0].get("video_source", video_id) if events else video_id
    report = generate_incident_report(video_id, video_name, events, synthesis)

    if as_pdf:
        pdf_bytes = report_to_pdf(report)
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={
                "Content-Disposition": f"attachment; filename=report_{video_id}.pdf",
                "Cache-Control": "no-store",
            },
        )

    if as_text:
        text = report_to_text(report)
        return Response(
            content=text,
            media_type="text/plain",
            headers={
                "Content-Disposition": f"attachment; filename=report_{video_id}.txt",
                "Cache-Control": "no-store",
            },
        )
    return report


# ─── Cross-Video Memory (Supermemory) ────────────────────────────────────────

@app.post("/api/memory/query")
def memory_query(req: MemoryQueryRequest):
    """Natural-language cross-video intelligence search via Supermemory."""
    from services.supermemory_client import query_intelligence
    return query_intelligence(query=req.query, video_id=req.video_id)


@app.get("/api/memory/debug")
def memory_debug():
    """Check Supermemory connectivity and what data is stored."""
    from services.supermemory_client import debug_supermemory
    return debug_supermemory()


@app.post("/api/memory/reindex")
def memory_reindex():
    """
    Re-push all processed videos from SQLite into Supermemory.
    Use this after processing new videos or if Supermemory was empty.
    """
    from services.supermemory_client import reindex_all_videos
    return reindex_all_videos()


# ─── Benchmarks ───────────────────────────────────────────────────────────────

@app.get("/api/benchmarks/modal")
def modal_benchmark():
    """Modal GPU compute performance metrics aggregated from all processed videos."""
    from services.db import list_videos
    videos = list_videos()

    total_gpu_s    = sum(v.get("gpu_time_s", 0) or 0 for v in videos)
    total_cpu_s    = sum(v.get("cpu_time_s", 0) or 0 for v in videos)
    total_subclips = sum(v.get("subclips",   0) or 0 for v in videos)
    total_chunks   = sum(v.get("chunks",     0) or 0 for v in videos)
    total_proc_s   = sum(v.get("processing_time_s", 0) or 0 for v in videos)

    # Sequential baseline: ~8s per subclip on a single CPU core (no GPU, no parallelism)
    serial_estimate_s = total_subclips * 8.0
    speedup = round(serial_estimate_s / total_gpu_s, 1) if total_gpu_s > 0 else 0.0

    return {
        "gpu_type":                settings.modal_gpu_type,
        "max_containers":          50,
        "peak_parallelism":        50,
        "total_videos_processed":  len(videos),
        "total_subclips_processed": total_subclips,
        "total_chunks":            total_chunks,
        "total_gpu_time_s":        round(total_gpu_s, 1),
        "total_cpu_time_s":        round(total_cpu_s, 1),
        "total_processing_s":      round(total_proc_s, 1),
        "avg_gpu_time_s":          round(total_gpu_s / len(videos), 1) if videos else 0.0,
        "avg_cpu_time_s":          round(total_cpu_s / len(videos), 1) if videos else 0.0,
        "estimated_serial_s":      round(serial_estimate_s, 1),
        "speedup_x":               speedup,
        "videos": [
            {
                "name":         v["name"],
                "chunks":       v.get("chunks", 0),
                "subclips":     v.get("subclips", 0),
                "gpu_time_s":   v.get("gpu_time_s", 0),
                "cpu_time_s":   v.get("cpu_time_s", 0),
                "processing_s": v.get("processing_time_s", 0),
            }
            for v in videos
        ],
    }


@app.get("/api/benchmarks/vectorai")
def vectorai_benchmark():
    """VectorAI (Actian) search latency benchmark — runs a live test query."""
    import time as _time
    from services.clip_search import hybrid_search, encode_text
    from services.db import get_stats

    # Measure CLIP text-encode latency
    t0 = _time.time()
    encode_text("person walking aggressive behavior surveillance")
    encode_ms = round((_time.time() - t0) * 1000, 1)

    # Measure end-to-end hybrid search latency (CLIP + SQLite)
    t1 = _time.time()
    results = hybrid_search(query="person walking", video_id=None, top_k=5)
    search_ms = round((_time.time() - t1) * 1000, 1)

    # Total vector count ≈ total events (each event has a 768-dim CLIP vector)
    s = get_stats()

    return {
        "collection":                "vigilant_clips",
        "dimensions":                768,
        "distance_metric":           "COSINE",
        "model":                     "CLIP ViT-L/14",
        "clip_encode_latency_ms":    encode_ms,
        "hybrid_search_latency_ms":  search_ms,
        "total_vectors":             s.get("total_events", 0),
        "results_returned":          len(results),
    }
