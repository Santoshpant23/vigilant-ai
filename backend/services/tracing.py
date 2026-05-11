"""
Vigilant-AI — OpenTelemetry Tracing
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Optional distributed tracing. Turns on only when
OTEL_EXPORTER_OTLP_ENDPOINT is set (e.g. http://localhost:4318/v1/traces for
a local Jaeger / Tempo / Honeycomb collector). Otherwise this module is a
no-op so dev keeps zero overhead.

Wires up:
  - Auto-instrumentation for FastAPI (every request becomes a server span)
  - Auto-instrumentation for httpx (outbound calls to Supermemory)
  - A module-level `tracer` for our own custom spans:
        from services.tracing import tracer
        with tracer.start_as_current_span("clip.search.hybrid") as span:
            span.set_attribute("video_id", video_id)
"""

from __future__ import annotations

from opentelemetry import trace

from services.config import settings
from services.logger import get_logger

logger = get_logger(__name__)


_initialized = False


def setup_tracing(app=None) -> None:
    """Idempotent: safe to call multiple times. Pass the FastAPI app to
    enable request instrumentation."""
    global _initialized
    if _initialized:
        return
    _initialized = True

    endpoint = settings.otel_exporter_otlp_endpoint
    if not endpoint:
        # No endpoint configured — keep API surface (`tracer`) but skip the
        # heavy setup. Spans created via the default tracer become no-ops.
        logger.info("OTel disabled (OTEL_EXPORTER_OTLP_ENDPOINT unset)")
        return

    # Lazy imports — only pay the import cost when actually enabled.
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

    resource = Resource.create({"service.name": settings.otel_service_name})
    provider = TracerProvider(resource=resource)
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint)))
    trace.set_tracer_provider(provider)

    # Auto-instrument FastAPI + httpx if available.
    if app is not None:
        try:
            from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
            FastAPIInstrumentor.instrument_app(app)
            logger.info("OTel: FastAPI auto-instrumented")
        except Exception as exc:
            logger.warning("OTel FastAPI instrumentation failed: %s", exc)

    try:
        from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
        HTTPXClientInstrumentor().instrument()
        logger.info("OTel: httpx auto-instrumented")
    except Exception as exc:
        logger.warning("OTel httpx instrumentation failed: %s", exc)

    logger.info("OTel tracing live — exporting to %s", endpoint)


# Module-level tracer. Callers use:
#   with tracer.start_as_current_span("op.name") as span: ...
# When tracing is disabled, these become cheap no-ops.
tracer = trace.get_tracer("vigilant-ai", "0.2.0")
