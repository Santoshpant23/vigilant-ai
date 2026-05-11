"""
Vigilant-AI — Supermemory Cross-Video Intelligence
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Uses Supermemory Context Engineering API to build persistent intelligence
across ALL processed videos — not just within one recording.

Container strategy (CONFIRMED working via live API tests):
  - Global pool : containerTag = "vigilant-ai"
    → Search across ALL videos (no video_id filter)
  - Per-video   : containerTag = "video:{video_id}"
    → Search within one specific video

Each video is stored in BOTH containers so both query modes work.

Supermemory /v4/search response shape (confirmed):
  { "results": [ { "memory"|"chunk": str, "similarity": float, "metadata": dict|null }, ...] }
"""

from __future__ import annotations
import os
import json
from typing import List, Dict, Any, Optional

from services.config import settings
from services.logger import get_logger

logger = get_logger(__name__)

GLOBAL_TAG = "vigilant-ai"   # all videos stored here for cross-video search


def _headers() -> Dict[str, str]:
    return {
        "Authorization": f"Bearer {settings.supermemory_api_key}",
        "Content-Type": "application/json",
    }


def _base_url() -> str:
    return settings.supermemory_base_url


def _is_configured() -> bool:
    return settings.supermemory_configured()


def _extract_memories(data: Dict) -> List[Dict]:
    """
    Parse the /v4/search response into a normalised list.

    Supermemory returns results with either:
      - "memory" key  (AI-extracted atomic fact)
      - "chunk"  key  (raw document chunk)
    Score is "similarity" (0–1).
    """
    memories = []
    for item in (data.get("results") or []):
        text = (
            item.get("memory")
            or item.get("chunk")
            or item.get("content")
            or item.get("text")
            or ""
        )
        memories.append({
            "content":  text,
            "score":    item.get("similarity", item.get("score", 0)),
            "metadata": item.get("metadata") or {},
        })
    return memories


# ─── Store video intelligence ─────────────────────────────────────────────────

def _build_document_content(
    video_id: str,
    video_name: str,
    synthesis: Dict,
    alerts: List[Dict],
    duration_s: float,
) -> str:
    risk_level  = synthesis.get("risk_level", "unknown")
    intent      = synthesis.get("intent", [])
    tags        = synthesis.get("tags", [])
    summary     = synthesis.get("summary", "")
    key_moments = synthesis.get("key_moments", [])

    moments_text = "\n".join(
        f"  {m.get('time','?')}: {m.get('description','')}"
        for m in key_moments[:5]
    )
    alert_captions = "\n".join(
        f"  [{e.get('start',0):.0f}s] {e.get('caption','')}"
        for e in sorted(
            alerts,
            key=lambda x: -(x.get("alert", {}).get("score", 0) if isinstance(x.get("alert"), dict) else 0)
        )[:5]
    )

    return f"""VIGILANT-AI VIDEO INTELLIGENCE RECORD

Video: {video_name}
Video ID: {video_id}
Duration: {duration_s:.0f}s
Risk Level: {risk_level.upper()}
Classifications: {', '.join(intent)}
Tags: {', '.join(tags)}
Total Alerts: {len(alerts)}

BEHAVIORAL SUMMARY:
{summary}

KEY MOMENTS:
{moments_text}

TOP ALERT CAPTIONS:
{alert_captions}
"""


def delete_video_intelligence(video_id: str) -> Dict[str, Any]:
    """Best-effort: ask Supermemory to remove every doc tagged with this
    video. Supermemory's REST surface for delete-by-tag varies; we try the
    documented paths and report what happened."""
    if not _is_configured():
        return {"ok": False, "reason": "not configured"}

    import httpx
    tag = f"video:{video_id}"
    results: Dict[str, Any] = {"tag": tag}

    # Try the documented v3 'delete by containerTag' endpoint.
    try:
        resp = httpx.delete(
            f"{_base_url()}/v3/documents",
            headers=_headers(),
            params={"containerTag": tag},
            timeout=15,
        )
        results["status_code"] = resp.status_code
        results["ok"] = 200 <= resp.status_code < 300
        return results
    except Exception as exc:
        logger.warning("Supermemory delete failed for %s: %s", tag, exc)
        results["ok"] = False
        results["error"] = str(exc)[:200]
        return results


def store_video_intelligence(
    video_id: str,
    video_name: str,
    synthesis: Dict,
    alerts: List[Dict],
    duration_s: float = 0,
) -> bool:
    """
    Store a video's behavioral intelligence in Supermemory after processing.
    Stores in TWO containers:
      1. Global "vigilant-ai" → cross-video search works
      2. Per-video "video:{id}" → per-video retrieval works
    """
    if not _is_configured():
        logger.warning("[WARN] Supermemory: no API key set (SUPERMEMORY_API_KEY). Skipping.")
        return False

    import httpx

    content = _build_document_content(video_id, video_name, synthesis, alerts, duration_s)
    risk_level = synthesis.get("risk_level", "unknown")

    metadata = {
        "video_id":    video_id,
        "video_name":  video_name,
        "risk_level":  risk_level,
        "duration_s":  duration_s,
        "alert_count": len(alerts),
        "intent":      ", ".join(synthesis.get("intent", [])),
        "tags":        ", ".join(synthesis.get("tags", [])),
    }

    ok = True
    for tag in [GLOBAL_TAG, f"video:{video_id}"]:
        try:
            resp = httpx.post(
                f"{_base_url()}/v3/documents",
                headers=_headers(),
                json={"content": content, "containerTag": tag, "metadata": metadata},
                timeout=15,
            )
            resp.raise_for_status()
            logger.info(f"[OK] Supermemory: stored '{video_name}' in [{tag}] (risk={risk_level})")
        except Exception as e:
            logger.error(f"[WARN] Supermemory store failed for tag [{tag}]: {e}")
            ok = False

    return ok


# ─── Query cross-video intelligence ──────────────────────────────────────────

def query_intelligence(
    query: str,
    video_id: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Natural-language search across stored video intelligence.

    If video_id is given  → search "video:{video_id}" container
    Otherwise             → search global "vigilant-ai" container

    Falls back to local SQLite summaries when Supermemory returns no results,
    ensuring the demo always produces a meaningful answer.
    """
    if not _is_configured():
        return {
            "query":      query,
            "answer":     "Supermemory is not configured. Set SUPERMEMORY_API_KEY.",
            "memories":   [],
            "configured": False,
            "source":     "unconfigured",
        }

    import httpx

    container = f"video:{video_id}" if video_id else GLOBAL_TAG

    body: Dict[str, Any] = {
        "q":            query,
        "containerTag": container,
        "searchMode":   "hybrid",
        "limit":        10,
    }

    try:
        resp = httpx.post(
            f"{_base_url()}/v4/search",
            headers=_headers(),
            json=body,
            timeout=20,
        )
        resp.raise_for_status()
        data = resp.json()
        memories = _extract_memories(data)

        if memories:
            answer = _synthesize_answer(query, memories)
            return {
                "query":      query,
                "answer":     answer,
                "memories":   memories[:5],
                "configured": True,
                "source":     "supermemory",
            }

        # ── Supermemory returned nothing → local SQLite fallback ─────────────
        logger.warning(f"[INFO] Supermemory: 0 results for '{query}' in [{container}]. Using SQLite fallback.")
        return _local_fallback(query, video_id)

    except Exception as e:
        logger.warning(f"⚠️  Supermemory query failed: {e}")
        return _local_fallback(query, video_id)


# ─── Local SQLite fallback ────────────────────────────────────────────────────

def _local_fallback(query: str, video_id: Optional[str] = None) -> Dict[str, Any]:
    """
    When Supermemory has no data, synthesize an answer directly from SQLite
    video_summaries so the demo always produces a useful response.
    """
    try:
        from services.db import get_conn
        with get_conn() as conn:
            if video_id:
                rows = conn.execute(
                    "SELECT vs.video_id, v.name, vs.summary, vs.risk_level, vs.intent, vs.tags, vs.key_moments "
                    "FROM video_summaries vs JOIN videos v ON vs.video_id = v.id "
                    "WHERE vs.video_id = ?",
                    (video_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT vs.video_id, v.name, vs.summary, vs.risk_level, vs.intent, vs.tags, vs.key_moments "
                    "FROM video_summaries vs JOIN videos v ON vs.video_id = v.id "
                    "ORDER BY vs.created_at DESC LIMIT 10"
                ).fetchall()

        if not rows:
            scope = f"video {video_id}" if video_id else "any processed video"
            return {
                "query":      query,
                "answer":     f"No intelligence data found for {scope}. Process a video first to build the intelligence database.",
                "memories":   [],
                "configured": True,
                "source":     "local_empty",
            }

        # Build local memory objects from summaries
        memories = []
        for r in rows:
            risk = (r["risk_level"] or "medium").upper()
            content = (
                f"Video: {r['name']}\n"
                f"Risk Level: {risk}\n"
                f"Classifications: {r['intent']}\n"
                f"Tags: {r['tags']}\n\n"
                f"Summary: {r['summary'] or ''}"
            )
            memories.append({
                "content":  content,
                "score":    1.0,
                "metadata": {"video_id": r["video_id"], "video_name": r["name"]},
            })

        answer = _synthesize_answer(query, memories)
        return {
            "query":      query,
            "answer":     answer,
            "memories":   memories[:5],
            "configured": True,
            "source":     "local_sqlite",
        }

    except Exception as e:
        return {
            "query":      query,
            "answer":     f"Intelligence query failed: {str(e)}",
            "memories":   [],
            "configured": True,
            "source":     "error",
        }


# ─── Gemini synthesis ─────────────────────────────────────────────────────────

def _synthesize_answer(query: str, memories: List[Dict]) -> str:
    """Use Gemini to synthesize a natural-language answer from retrieved memory chunks."""
    if not memories:
        return "No relevant incidents found in the cross-video intelligence database."

    from services.gemini_synthesis import _call_gemini

    context = "\n\n---\n\n".join(
        m.get("content", "")[:600] for m in memories[:4]
    )

    prompt = f"""You are a security intelligence analyst reviewing surveillance footage records.
A user asked: "{query}"

RETRIEVED INTELLIGENCE FROM PAST VIDEOS:
{context}

Answer the question based solely on the intelligence above.
Be specific: mention video names, risk levels, timestamps if available.
Keep it to 3-5 sentences. Do NOT use markdown."""

    return _call_gemini(prompt, max_tokens=400) or "Unable to synthesize answer from retrieved memories."


# ─── Reindex all existing videos ─────────────────────────────────────────────

def reindex_all_videos() -> Dict[str, Any]:
    """
    Push all existing processed videos from SQLite into Supermemory.
    Useful when Supermemory was empty or when containerTag strategy changed.
    """
    if not _is_configured():
        return {"ok": False, "error": "Supermemory not configured", "stored": 0, "failed": 0}

    try:
        from services.db import get_conn
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT vs.video_id, v.name, vs.summary, vs.risk_level, "
                "vs.intent, vs.tags, vs.key_moments, v.duration_s "
                "FROM video_summaries vs JOIN videos v ON vs.video_id = v.id"
            ).fetchall()
    except Exception as e:
        return {"ok": False, "error": str(e), "stored": 0, "failed": 0}

    stored = 0
    failed = 0
    results = []

    for r in rows:
        video_id   = r["video_id"]
        video_name = r["name"]

        synthesis = {
            "summary":     r["summary"] or "",
            "risk_level":  r["risk_level"] or "medium",
            "intent":      json.loads(r["intent"] or "[]"),
            "tags":        json.loads(r["tags"] or "[]"),
            "key_moments": json.loads(r["key_moments"] or "[]"),
        }

        ok = store_video_intelligence(
            video_id=video_id,
            video_name=video_name,
            synthesis=synthesis,
            alerts=[],
            duration_s=r["duration_s"] or 0,
        )
        if ok:
            stored += 1
            results.append({"video": video_name, "status": "stored"})
        else:
            failed += 1
            results.append({"video": video_name, "status": "failed"})

    return {
        "ok":     failed == 0,
        "stored": stored,
        "failed": failed,
        "videos": results,
    }


# ─── Debug / health check ─────────────────────────────────────────────────────

def debug_supermemory() -> Dict[str, Any]:
    """Check Supermemory connectivity and what's stored in each container."""
    info: Dict[str, Any] = {
        "configured": _is_configured(),
        "api_key_prefix": settings.supermemory_api_key[:12] if settings.supermemory_api_key else "MISSING",
        "global_tag": GLOBAL_TAG,
    }

    if not _is_configured():
        return info

    import httpx

    # Ping search with a broad query to count results in global container
    try:
        resp = httpx.post(
            f"{_base_url()}/v4/search",
            headers=_headers(),
            json={"q": "video surveillance incident", "containerTag": GLOBAL_TAG,
                  "searchMode": "hybrid", "limit": 50},
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
        memories = _extract_memories(data)
        info["global_result_count"] = len(memories)
        info["global_sample"] = [m["content"][:80] for m in memories[:3]]
        info["global_search_ok"] = True
    except Exception as e:
        info["global_search_ok"] = False
        info["global_search_error"] = str(e)

    # Check SQLite summary count
    try:
        from services.db import get_conn
        with get_conn() as conn:
            count = conn.execute("SELECT COUNT(*) as n FROM video_summaries").fetchone()["n"]
        info["sqlite_summary_count"] = count
    except Exception as e:
        info["sqlite_error"] = str(e)

    return info


# ─── Get memory for a specific video (kept for API compat) ────────────────────

def get_video_memory(video_id: str) -> Dict[str, Any]:
    """Retrieve what Supermemory knows about a specific video."""
    if not _is_configured():
        return {"video_id": video_id, "memories": [], "configured": False}

    import httpx
    try:
        resp = httpx.post(
            f"{_base_url()}/v4/search",
            headers=_headers(),
            json={
                "q":            "incident alert surveillance",
                "containerTag": f"video:{video_id}",
                "searchMode":   "hybrid",
                "limit":        5,
            },
            timeout=15,
        )
        resp.raise_for_status()
        memories = _extract_memories(resp.json())
        return {"video_id": video_id, "memories": memories[:3], "configured": True}
    except Exception as e:
        return {"video_id": video_id, "memories": [], "configured": True, "error": str(e)}
