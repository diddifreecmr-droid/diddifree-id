"""Best-effort OpenTelemetry tracing for DiddiFreeID.

Tracing is deliberately optional. A missing or unreachable DiddiObserve
collector must only drop telemetry, never affect identity operations.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import FastAPI
from opentelemetry import context, propagate, trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased

from identity_app.core.metrics import observe_telemetry_dropped
from identity_app.core.observability import service_identity
from identity_app.core.settings import settings

logger = logging.getLogger(__name__)
_configured = False
# Telegram puts the bot credential in the URL path (`/bot<id>:<secret>/...`).
_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_PATH_SECRET = re.compile(r"(?i)/bot[^/]+")


def clean_url(url: str) -> str:
    """URL safe for span attributes: no credential in the path, no query, no fragment."""

    parts = urlsplit(url)
    path = _PATH_SECRET.sub("/bot***", parts.path)
    return f"{parts.scheme}://{parts.netloc}{path}" if parts.scheme else path


def _clean_span_url(span, request) -> None:  # noqa: ANN001
    """httpx instrumentation hook: overwrite the URL attributes with the cleaned one."""

    if span is None or not span.is_recording():
        return
    cleaned = clean_url(str(request.url))
    span.set_attribute("url.full", cleaned)
    span.set_attribute("http.url", cleaned)


async def _clean_span_url_async(span, request) -> None:  # noqa: ANN001
    _clean_span_url(span, request)


class _CountingSpanExporter(SpanExporter):
    """Count failed OTLP exports without surfacing them to business code."""

    def __init__(self, delegate: SpanExporter) -> None:
        self._delegate = delegate

    def export(self, spans: Sequence) -> SpanExportResult:  # noqa: ANN001
        try:
            result = self._delegate.export(spans)
        except Exception:
            observe_telemetry_dropped(signal="traces", reason="export_exception", count=len(spans))
            return SpanExportResult.FAILURE
        if result is not SpanExportResult.SUCCESS:
            observe_telemetry_dropped(signal="traces", reason="export_failed", count=len(spans))
        return result

    def shutdown(self) -> None:
        self._delegate.shutdown()


def _headers() -> dict[str, str]:
    """Parse OTLP headers without ever logging their values."""

    result: dict[str, str] = {}
    for item in settings.otel_exporter_otlp_headers.split(","):
        key, separator, value = item.partition("=")
        if separator and key.strip() and value.strip():
            result[key.strip()] = value.strip()
    return result


def configure_tracing(app: FastAPI | None = None) -> bool:
    """Configure tracing once, returning false when it is intentionally off.

    Export runs through a batch processor; exporter outages are handled outside
    request execution and only cause spans to be discarded.
    """

    global _configured
    if _configured:
        return True
    if not settings.otel_enabled:
        logger.info("tracing_disabled", extra={"event": "observability.tracing.disabled"})
        return False
    endpoint = settings.resolved_otel_traces_endpoint
    if not endpoint:
        logger.warning(
            "tracing_endpoint_missing",
            extra={"event": "observability.tracing.endpoint_missing"},
        )
        return False

    try:
        identity = service_identity()
        resource = Resource.create(
            {
                **identity.as_resource_attributes(),
            },
        )
        provider = TracerProvider(
            resource=resource,
            sampler=ParentBased(TraceIdRatioBased(settings.otel_trace_sample_ratio)),
        )
        exporter = _CountingSpanExporter(
            OTLPSpanExporter(
                endpoint=endpoint,
                headers=_headers(),
                certificate_file=settings.otel_exporter_otlp_certificate or None,
                timeout=settings.otel_export_timeout_seconds,
            )
        )
        provider.add_span_processor(
            BatchSpanProcessor(
                exporter,
                max_queue_size=2_048,
                schedule_delay_millis=5_000,
                export_timeout_millis=int(settings.otel_export_timeout_seconds * 1_000),
            ),
        )
        trace.set_tracer_provider(provider)
        if app is not None:
            # Starlette builds its middleware stack when the server first calls
            # the app (the lifespan call), so instrumenting later silently
            # produces no spans. `main.py` therefore calls this before serving.
            if app.middleware_stack is None:
                FastAPIInstrumentor.instrument_app(app)
            else:
                logger.warning(
                    "tracing_app_already_started",
                    extra={"event": "observability.tracing.app_already_started"},
                )
        HTTPXClientInstrumentor().instrument(
            request_hook=_clean_span_url,
            async_request_hook=_clean_span_url_async,
        )
        _configured = True
        logger.info("tracing_configured", extra={"event": "observability.tracing.configured"})
        return True
    except Exception:
        # An observability setup defect must never take the identity service
        # down. Operators still receive a local structured error log.
        logger.exception("tracing_configuration_failed", extra={"event": "observability.tracing.failed"})
        return False


def shutdown_tracing() -> None:
    """Flush best-effort spans when the process is stopping."""

    if not _configured:
        return
    try:
        provider = trace.get_tracer_provider()
        force_flush = getattr(provider, "force_flush", None)
        if force_flush is not None:
            force_flush(timeout_millis=int(settings.otel_export_timeout_seconds * 1000))
        shutdown = getattr(provider, "shutdown", None)
        if shutdown is not None:
            shutdown()
    except Exception:
        logger.warning(
            "tracing_shutdown_failed",
            exc_info=True,
            extra={"event": "observability.tracing.shutdown_failed"},
        )


def inject_trace_context() -> dict[str, str]:
    """Return W3C headers for an asynchronous event envelope."""

    carrier: dict[str, str] = {}
    propagate.inject(carrier)
    return {key: value for key, value in carrier.items() if key in {"traceparent", "tracestate"}}


@contextmanager
def consume_event_trace_context(headers: dict[str, str], name: str) -> Iterator[None]:
    """Resume a propagated Redis Stream trace (and request id) in a consuming worker.

    DiddiFreeID currently publishes domain events but does not consume them.
    The helper keeps the cross-service contract explicit for future local
    consumers without changing the published domain-event payload.
    """

    # Lazy import: `core.logging` imports this module.
    from identity_app.core.logging import reset_request_id, set_request_id

    extracted = propagate.extract(headers)
    token = context.attach(extracted)
    request_id = headers.get("request_id")
    request_id_token = set_request_id(request_id) if request_id and _REQUEST_ID.fullmatch(request_id) else None
    try:
        with trace.get_tracer(__name__).start_as_current_span(name):
            yield
    finally:
        if request_id_token is not None:
            reset_request_id(request_id_token)
        context.detach(token)


def current_trace_fields() -> dict[str, str]:
    """Expose safe trace identifiers for structured logs only."""

    span_context = trace.get_current_span().get_span_context()
    if not span_context.is_valid:
        return {}
    return {
        "trace_id": f"{span_context.trace_id:032x}",
        "span_id": f"{span_context.span_id:016x}",
    }


@contextmanager
def scheduled_job_trace(job_type: str) -> Iterator[str]:
    """Give every scheduled execution its own trace and opaque execution id."""

    execution_id = uuid4().hex
    with trace.get_tracer(__name__).start_as_current_span(f"job.{job_type}") as span:
        if span.is_recording():
            span.set_attribute("diddi.job.type", job_type)
            span.set_attribute("diddi.job.execution_id", execution_id)
        yield execution_id
