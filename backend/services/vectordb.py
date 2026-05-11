"""
Vigilant-AI — Actian VectorAI DB Service
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Wraps the actiancortex Python client for:
  - Storing CLIP embeddings (768-dim) per event
  - Similarity search by text query or event ID
  - Filtered search (by event type, alert stage, time range)

Prerequisites:
  docker compose up -d    # starts VectorAI DB on localhost:50051
  pip install ./actiancortex-0.1.0b1-py3-none-any.whl

Collection layout:
  name      : "vigilant_events"
  dimension : 768   (CLIP ViT-L/14 output)
  metric    : COSINE
  payload   : full EventJSON fields (except the embedding itself)
"""

from __future__ import annotations
import zlib
from typing import List, Dict, Any, Optional

from services.config import settings
from services.logger import get_logger

logger = get_logger(__name__)


def _stable_vec_id(clip_id: str) -> int:
    # CRC32 is deterministic across processes (unlike Python's randomized hash()),
    # so re-ingesting the same clip_id upserts rather than duplicating, and
    # search_similar_to_event can look up vectors stored in a previous run.
    return zlib.crc32(clip_id.encode("utf-8")) & 0x7FFFFFFF


# ─── Config ───────────────────────────────────────────────────────────────────
COLLECTION_NAME = "vigilant_events"
EMBEDDING_DIM   = 768                    # CLIP ViT-L/14
DISTANCE_METRIC = "COSINE"               # best for CLIP embeddings
DEFAULT_TOP_K   = 10

# Deadlines for sync gRPC calls so a stuck VectorAI never hangs a request.
_VECTORAI_SEARCH_TIMEOUT_S = 15.0
_VECTORAI_UPSERT_TIMEOUT_S = 30.0  # batches can be larger


def _host() -> str:
    """VectorAI host:port. Read at call time so tests can override via settings."""
    return settings.vectordb_host


def _get_client():
    """Return a connected CortexClient. Import inside fn so it's not a local dep."""
    from cortex import CortexClient, DistanceMetric
    return CortexClient(_host()), DistanceMetric


# ─── Collection Setup ─────────────────────────────────────────────────────────

def ensure_collection() -> None:
    """
    Create the 'vigilant_events' collection if it doesn't exist yet.
    Safe to call multiple times (idempotent).
    """
    from cortex import CortexClient, DistanceMetric

    with CortexClient(_host()) as client:
        version, uptime = client.health_check()
        logger.info(f"✅ Actian VectorAI connected | version={version} uptime={uptime:.0f}s")

        if not client.has_collection(COLLECTION_NAME):
            client.create_collection(
                name            = COLLECTION_NAME,
                dimension       = EMBEDDING_DIM,
                distance_metric = DistanceMetric.COSINE,
            )
            logger.info(f"✅ Collection '{COLLECTION_NAME}' created (dim={EMBEDDING_DIM}, COSINE)")
        else:
            logger.info(f"ℹ️  Collection '{COLLECTION_NAME}' already exists")


# ─── Ingest ───────────────────────────────────────────────────────────────────

def ingest_events(events: List[Dict[str, Any]]) -> int:
    """
    Batch-insert a list of EventJSON dicts into VectorAI DB.
    Each event must have a '_clip_embedding' (768-dim list) and 'clip_id'.
    Handles nested [[768 floats]] format by flattening.

    Returns number of events successfully inserted.
    """
    from cortex import CortexClient

    def _flatten_embedding(emb):
        """Flatten [[768 floats]] → [768 floats] and parse JSON strings.
        Also coerces all elements to Python float so cortex client never
        rejects the vector with 'must be real number, not list/int'.
        """
        if not emb:
            return None

        import json
        if isinstance(emb, str):
            try:
                emb = json.loads(emb)
            except Exception:
                return None

        # Unwrap single-element nesting: [[...]] → [...]
        if isinstance(emb, list) and len(emb) > 0 and isinstance(emb[0], list):
            emb = emb[0]

        if not (isinstance(emb, list) and len(emb) == EMBEDDING_DIM):
            return None

        # Coerce every element to a plain Python float.
        # Numpy floats, torch scalars, or ints will all satisfy cortex's
        # type check after this, and json round-trips stay as floats.
        try:
            emb = [float(x) for x in emb]
        except (TypeError, ValueError):
            return None

        return emb

    # Filter and flatten embeddings
    valid = []
    for e in events:
        raw = e.get("_clip_embedding") or e.get("clip_embedding")
        flat = _flatten_embedding(raw)
        if flat:
            e["_flat_embedding"] = flat
            valid.append(e)

    if not valid:
        logger.warning("⚠️  No valid embeddings to insert")
        return 0

    # Build ids, vectors, payloads
    # VectorAI requires integer IDs — we derive a stable int from clip_id
    ids:      List[int]        = []
    vectors:  List[List[float]] = []
    payloads: List[Dict]       = []

    for e in valid:
        # clip_id format: "c00_w0003" → deterministic stable int
        vec_id = _stable_vec_id(e["clip_id"])
        ids.append(vec_id)
        vectors.append(e["_flat_embedding"])

        # Payload = everything except heavy fields
        payload = {k: v for k, v in e.items()
                   if not k.startswith("_") and k != "clip_embedding"}
        # Flatten nested dicts for VectorAI payload
        if "event" in payload and isinstance(payload["event"], dict):
            payload["event_label"] = payload["event"].get("label", "")
            payload["event_confidence"] = payload["event"].get("confidence", 0)
        if "alert" in payload and isinstance(payload["alert"], dict):
            payload["alert_score"] = payload["alert"].get("score", 0)
            payload["alert_stage"] = payload["alert"].get("stage", "none")
        if "time" in payload and isinstance(payload["time"], dict):
            payload["start_ms"] = payload["time"].get("start_ms")
            payload["end_ms"] = payload["time"].get("end_ms")
        # Ensure video_id is in payload for per-video filtering.
        # Must match api/main.py and ingest.py normalization (lowercased).
        if "video_source" in payload:
            payload["video_id"] = payload["video_source"].replace(".", "_").replace(" ", "_").lower()
        payloads.append(payload)

    from services.timeouts import with_deadline
    with CortexClient(_host()) as client:
        with_deadline(
            _VECTORAI_UPSERT_TIMEOUT_S,
            client.batch_upsert,
            COLLECTION_NAME,
            ids=ids,
            vectors=vectors,
            payloads=payloads,
        )
        with_deadline(_VECTORAI_UPSERT_TIMEOUT_S, client.flush, COLLECTION_NAME)

    logger.info(f"✅ Inserted {len(valid)} events into VectorAI (skipped {len(events)-len(valid)} errors)")
    return len(valid)


# ─── Search ───────────────────────────────────────────────────────────────────

def search_by_vector(
    query_vector: List[float],
    top_k: int = DEFAULT_TOP_K,
    min_alert_score: Optional[float] = None,
    event_type: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    Find the top-k most similar events to a query embedding.
    Optionally filter by minimum alert_score or event_type label.

    Returns list of result dicts (payload + similarity score).
    """
    from cortex import CortexClient
    from cortex.filters import Filter, Field

    from services.timeouts import with_deadline
    with CortexClient(_host()) as client:
        # Build optional Filter DSL
        if min_alert_score is not None or event_type is not None:
            f = Filter()
            if min_alert_score is not None:
                f = f.must(Field("alert_score").range(gte=float(min_alert_score)))
            if event_type is not None:
                # Payload stores the label as 'event_label' (see ingest_events above).
                f = f.must(Field("event_label").eq(event_type))
            results = with_deadline(
                _VECTORAI_SEARCH_TIMEOUT_S,
                client.search_filtered,
                COLLECTION_NAME, query_vector, f, top_k=top_k,
            )
        else:
            results = with_deadline(
                _VECTORAI_SEARCH_TIMEOUT_S,
                client.search,
                COLLECTION_NAME, query_vector, top_k=top_k,
            )

    return [
        {
            "clip_id":     r.payload.get("clip_id"),
            "start":       r.payload.get("start"),
            "end":         r.payload.get("end"),
            "caption":     r.payload.get("caption"),
            "alert_score": r.payload.get("alert_score"),
            "alert_stage": r.payload.get("alert_stage"),
            "similarity":  round(float(r.score), 4),
            "payload":     r.payload,
        }
        for r in results
        if r.payload is not None
    ]


def search_similar_to_event(
    clip_id: str,
    top_k: int = DEFAULT_TOP_K,
    cross_video: bool = True,
) -> List[Dict[str, Any]]:
    """
    'Find similar events' — given a clip_id, find the most similar events.
    Retrieves the stored vector by ID then searches for nearest neighbours.

    cross_video=True returns matches from any video (default — strongest
    'wow' for cross-video pattern discovery). Set to False if you ever
    want to restrict to the same video as the source clip.
    """
    from cortex import CortexClient
    from services.timeouts import with_deadline

    vec_id = _stable_vec_id(clip_id)
    with CortexClient(_host()) as client:
        record = with_deadline(_VECTORAI_SEARCH_TIMEOUT_S, client.get, COLLECTION_NAME, vec_id)
        if record is None:
            return []
        source_video_id = record.payload.get("video_id") if record.payload else None
        # Exclude the source clip itself from results.
        candidates = with_deadline(
            _VECTORAI_SEARCH_TIMEOUT_S,
            client.search,
            COLLECTION_NAME, record.vector, top_k=top_k + 1,
        )
        results = [
            {
                "clip_id":      r.payload.get("clip_id"),
                "video_id":     r.payload.get("video_id"),
                "video_source": r.payload.get("video_source"),
                "start":        r.payload.get("start"),
                "end":          r.payload.get("end"),
                "caption":      r.payload.get("caption"),
                "alert_stage":  r.payload.get("alert_stage"),
                "alert_score":  r.payload.get("alert_score"),
                "similarity":   round(float(r.score), 4),
            }
            for r in candidates
            if r.payload is not None
            and r.payload.get("clip_id") != clip_id   # exclude self
        ]
        if not cross_video and source_video_id:
            results = [r for r in results if r.get("video_id") == source_video_id]
        return results[:top_k]


# ─── Delete ───────────────────────────────────────────────────────────────────

def delete_clips(clip_ids: List[str]) -> int:
    """Best-effort batch-delete by clip_id. Returns the count attempted.

    The cortex client API surface for delete varies across versions; we try
    a few names and fall back to a per-id loop if none match.
    """
    if not clip_ids:
        return 0
    from cortex import CortexClient
    from services.timeouts import with_deadline

    ids = [_stable_vec_id(cid) for cid in clip_ids]

    with CortexClient(_host()) as client:
        # Try the canonical bulk-delete name first.
        for method_name in ("batch_delete", "delete_many", "delete_batch"):
            fn = getattr(client, method_name, None)
            if callable(fn):
                try:
                    with_deadline(_VECTORAI_UPSERT_TIMEOUT_S, fn, COLLECTION_NAME, ids)
                    return len(ids)
                except Exception as exc:
                    logger.warning("vectordb.%s failed: %s — trying next", method_name, exc)

        # Fall back to single-id delete.
        delete_one = getattr(client, "delete", None)
        if not callable(delete_one):
            logger.warning("cortex client has no delete method — skipping VectorAI cleanup")
            return 0
        deleted = 0
        for vec_id in ids:
            try:
                with_deadline(_VECTORAI_SEARCH_TIMEOUT_S, delete_one, COLLECTION_NAME, vec_id)
                deleted += 1
            except Exception as exc:
                logger.warning("vectordb.delete(%d) failed: %s", vec_id, exc)
        return deleted


# ─── Stats ────────────────────────────────────────────────────────────────────

def collection_stats() -> Dict[str, Any]:
    """Return basic stats about the vigilant_events collection."""
    from cortex import CortexClient
    with CortexClient(_host()) as client:
        stats = client.get_stats(COLLECTION_NAME)
        count = client.count(COLLECTION_NAME)
        return {"collection": COLLECTION_NAME, "count": count, "stats": str(stats)}


# ─── CLI test ─────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    logger.info("🔌 Testing Actian VectorAI connection...")
    ensure_collection()
    stats = collection_stats()
    logger.info(f"📊 Collection stats: {stats}")
    logger.info("✅ VectorAI DB test passed")
