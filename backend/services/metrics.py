"""
Vigilant-AI — Prometheus Metrics
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Application metrics exported in Prometheus text format at /metrics.

What we track:
  • http_requests_total{method, route, status}      — every request
  • http_request_duration_seconds{method, route}    — request latency hist
  • vigilant_uploads_total{result}                  — upload outcomes
  • vigilant_alerts_emitted_total{stage}            — Stage A/B/C counts
  • vigilant_chat_requests_total                    — chat calls
  • vigilant_search_seconds                         — hybrid_search latency

We avoid high-cardinality labels (no user_id, no video_id) so /metrics
stays scrape-friendly even with thousands of videos.
"""

from __future__ import annotations

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Histogram,
    generate_latest,
)

# Use the default global registry so any third-party libs that ship metrics
# (e.g. opentelemetry) land in the same /metrics output.

# ─── HTTP ───────────────────────────────────────────────────────────────────
HTTP_REQUESTS = Counter(
    "http_requests_total",
    "Total HTTP requests by route + outcome.",
    ["method", "route", "status"],
)

HTTP_DURATION = Histogram(
    "http_request_duration_seconds",
    "End-to-end HTTP request duration.",
    ["method", "route"],
    # Buckets tuned to our latency profile: <50ms = trivial, ~200ms =
    # hybrid_search first phase, 1-3s = Gemini chat, 30s+ = long synthesis.
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0),
)


# ─── Application-domain ──────────────────────────────────────────────────────
UPLOADS = Counter(
    "vigilant_uploads_total",
    "Video upload outcomes.",
    ["result"],   # queued | done | error
)

ALERTS_EMITTED = Counter(
    "vigilant_alerts_emitted_total",
    "Alerts emitted by stage. Incremented at ingest time.",
    ["stage"],    # A | B | C  (we don't track 'none' — useless cardinality)
)

CHAT_REQUESTS = Counter(
    "vigilant_chat_requests_total",
    "RAG chat calls (sync + streaming).",
    ["mode"],     # sync | stream
)

SEARCH_SECONDS = Histogram(
    "vigilant_search_seconds",
    "hybrid_search end-to-end latency (CLIP + caption merge).",
    buckets=(0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5),
)


def render() -> tuple[bytes, str]:
    """Render the registry to Prometheus text format. Returns (body, content_type)."""
    return generate_latest(), CONTENT_TYPE_LATEST
