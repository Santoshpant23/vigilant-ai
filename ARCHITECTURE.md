# Vigilant AI — Architecture

## System overview

```
┌─────────────────┐                   ┌──────────────────────────┐
│  React 19 SPA   │ ── REST + SSE ──▶ │   FastAPI (uvicorn)      │
│  Vite + TS      │ ◀─ stream ────── │   api/main.py            │
│  vigilant-ai/   │                   │                          │
└─────────────────┘                   │  ┌─ services/ ──────────┐│
                                      │  │ config (settings)    ││
                                      │  │ logger (json/text)   ││
                                      │  │ tracing (OTel)       ││
                                      │  │ db (SQLite)          ││
                                      │  │ vectordb (Cortex)    ││
                                      │  │ clip_search          ││
                                      │  │ gemini_synthesis     ││
                                      │  │ supermemory_client   ││
                                      │  │ incident_report      ││
                                      │  │ ingest               ││
                                      │  │ timeouts             ││
                                      │  └─────────────────────┘│
                                      │  ┌─ api/ ──────────────┐│
                                      │  │ deps (auth, limit)   ││
                                      │  │ main (routes)        ││
                                      │  └─────────────────────┘│
                                      └────────┬─────────────────┘
                                               │
                          ┌────────────────────┼───────────────────────┐
                          │                    │                       │
                  ┌───────▼─────────┐  ┌───────▼────────┐    ┌─────────▼──────────┐
                  │ Modal (A100)    │  │ Actian Cortex  │    │ Supermemory + Gemini│
                  │ workers/        │  │ vector DB      │    │ (HTTP/REST)         │
                  │ inference.py    │  │ (gRPC :50051)  │    │                     │
                  │ - YOLO11-L      │  │ 768-dim CLIP   │    │  - cross-video mem  │
                  │ - CLIP ViT-L/14 │  │ COSINE         │    │  - 2.0 vision       │
                  │ - Qwen2.5-VL-7B │  │                │    │  - 2.5 synthesis    │
                  │ - Gemini Vision │  │                │    │                     │
                  └─────────────────┘  └────────────────┘    └─────────────────────┘
```

## Data flow — upload

1. **Frontend** posts `multipart/form-data` to `POST /api/upload` (chunked, up to 5 GB).
2. **FastAPI** sanitizes filename (`_safe_filename`), streams to `backend/uploads/`, returns immediately with `video_id`. A FastAPI `BackgroundTask` starts the pipeline.
3. **Background worker** uploads file to Modal Volume `vigilant-videos`.
4. **Modal CPU phase** (`chunk_and_score.map`): video is split into 5-min chunks; each chunk is motion-scored and emits N "sub-clips" (10s windows of active scenes).
5. **Modal GPU phase** (`extract_from_window.map`): each sub-clip runs YOLO + CLIP + Qwen-VL + Gemini Vision in parallel on an A100. Output = a list of event dicts with embeddings, captions, alert stages.
6. **Ingest pipeline** (`services/ingest.py`):
   - Insert structured rows into SQLite (videos, events, tracks, alerts).
   - Push CLIP embeddings into Actian Cortex (cosine search).
   - Call Gemini 2.5 Flash for **holistic synthesis** (risk, intent, key moments) — with the safety net in `_validate_synthesis` overriding bad synthesis when ≥30 % of clips carry a threat CV label.
   - Push behavioral intelligence to Supermemory (global tag + per-video tag).
7. **Frontend** polls `GET /api/upload/status/{video_id}` until `status: done`.

## Data flow — chat (two-phase SSE)

`POST /api/chat/stream` opens a Server-Sent Events response with two phases:

```
Phase 1 (under 200ms):       event: results
                              data: { count, results[] }      ← clips appear instantly

Phase 2 (streaming):         event: token
                              data: "..."                      ← Gemini narrative tokens
                              ...
                              event: done
                              data: {}
```

Retrieval (under the hood):
- `services/clip_search.hybrid_search()` runs **two queries in parallel** via a `ThreadPoolExecutor(max_workers=2)`:
  1. CLIP semantic KNN through Actian Cortex
  2. Caption keyword search against SQLite (with query expansion)
- Results merged with the semantic results ranked first, then any caption-only hits.

## Authoritative signal chain (synthesis)

When Gemini's natural-language synthesis disagrees with computer-vision labels, **CV wins**. This is enforced in two places:

1. **Prompt-level** (`services/gemini_synthesis.py`): the system prompt explicitly says *"CV_LABEL is the output of computer vision. It is authoritative. Trust CV_LABEL over captions."*
2. **Post-processing safety net** (`services/ingest._validate_synthesis`): if ≥30 % of clips have a threat label but synthesis output says `normal_activity`, intent + risk are programmatically overridden. Similarly, if ≥50 % of clips fired alerts but synthesis claims low risk, it's bumped to medium.

## Failure modes & degradation

| Component down | Symptom | Degradation path |
|---|---|---|
| **Modal** | upload sits in `processing` | timeout from frontend after polling; user reuploads later |
| **Actian Cortex** | CLIP semantic search returns 0 | hybrid_search falls back to caption-only matches; warning in logs |
| **Gemini API rate-limited** | synthesis & chat get HTTP 429 | retry with exponential backoff (max 3 attempts); on full exhaust, `_default_synthesis` returns label-only summary |
| **Gemini SDK hangs** | request would block forever | `services/timeouts.with_deadline` raises `DeadlineExceeded` after 60s (synthesis) / 30s (chat) |
| **Supermemory** | cross-video query returns nothing | `_local_fallback` queries SQLite `video_summaries` and synthesizes via Gemini |
| **CLIP local deps missing** | semantic encode raises `RuntimeError` | logged once, then disabled for the process; caption search continues |
| **SQLite locked** | DB ops fail intermittently | `journal_mode=WAL` mitigates; under heavy contention we'd need Postgres (see ROADMAP) |

## Key engineering decisions

### CLIP — sub-module access instead of `get_image_features()`

`transformers.CLIPModel.get_image_features()` has version-dependent return shapes. To stay version-stable we call sub-modules directly:

```python
vision_out = clip.vision_model(pixel_values=...)
pooled     = vision_out.pooler_output           # [N, 1024] CLS
feats      = clip.visual_projection(pooled)     # [N, 768]
```

Same pattern on the text side. Verified shape every release.

### Dual-VLM merging — quality from Gemini, flags from Qwen

Each sub-clip is captioned by Gemini Vision (API) and Qwen2.5-VL-7B (on-GPU) **in parallel**:

- Caption text: prefer Gemini (better natural language).
- Boolean threat flags (`is_fighting`, `is_stealing`, ...): **OR-union** so neither model under-calls a real threat.
- If Gemini times out, Qwen's caption is used as fallback.

### Deterministic VectorAI IDs (CRC32 not `hash()`)

Python's string `hash()` is randomized per process (`PYTHONHASHSEED`). Using it for VectorAI primary keys would mean restarting the server produces different IDs for the same `clip_id` — duplicates on re-ingest, no possibility of looking up vectors stored in a previous run.

We use `zlib.crc32(clip_id.encode("utf-8")) & 0x7FFFFFFF` (see `services/vectordb._stable_vec_id`).

### Bounded `_jobs` dict

The in-process job-state dictionary is capped at `MAX_JOBS_IN_MEMORY` (default 200) entries with a FIFO eviction that prefers evicting terminal (`done`/`error`) entries first. Prevents unbounded memory growth in long-running deployments.

### Two-phase SSE for chat

Most RAG chatbots make users wait for the LLM to finish before they see anything. We split it:

- **Phase 1**: `hybrid_search` returns clip hits in under 200 ms → emit `event: results` immediately so the UI can render thumbnails.
- **Phase 2**: stream Gemini tokens via `event: token` while the user reads the clips.

This makes the system *feel* significantly faster.

## Scaling envelope (Phase 1)

| Limit | Why |
|---|---|
| ~200 concurrent uploads tracked | in-memory `_jobs` dict cap; lifted by Redis/RQ — see ROADMAP |
| ~50 parallel Modal containers | Modal default + plan tier; lift by raising container limits in `workers/inference.py` |
| ~10 M vectors per Cortex instance | single-node Cortex; sharding listed in ROADMAP |
| ~1 RPS sustained (single uvicorn) | run with `--workers N` or behind k8s HPA for more |
| 30 RPM / 1 M tokens-day on Gemini free tier | upgrade to paid tier for prod |
