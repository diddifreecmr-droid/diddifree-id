"""Request correlation (standard section 10, P1-P6) - ticket 177."""

from __future__ import annotations

import httpx
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from identity_app.core import tracing
from identity_app.core.http_client import correlated_async_client
from identity_app.core.logging import get_request_id, new_request_id, reset_request_id, set_request_id
from tests.conftest import API


def test_alias_is_used_only_when_x_request_id_is_absent():
    assert new_request_id(None, "alias-1") == "alias-1"
    assert new_request_id("good.id_1", "alias-1") == "good.id_1"
    # Present but invalid: replaced by a fresh id, never swapped for the alias.
    replaced = new_request_id("bad id!", "alias-1")
    assert replaced not in {"bad id!", "alias-1"} and len(replaced) == 32
    assert new_request_id(None, None) != new_request_id(None, None)


async def test_invalid_request_id_is_not_replaced_by_the_alias(client):
    response = await client.get(
        f"{API}/health",
        headers={"X-Request-ID": "bad id!", "X-Correlation-ID": "alias-2"},
    )
    assert response.headers["X-Request-ID"] not in {"bad id!", "alias-2"}


def test_cors_allows_traceparent():
    from identity_app.main import app

    cors = next(m for m in app.user_middleware if m.cls.__name__ == "CORSMiddleware")
    assert "traceparent" in cors.kwargs["allow_headers"]


async def _echo_headers(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"x_request_id": request.headers.get("X-Request-ID")})


async def test_outgoing_call_carries_the_current_request_id():
    token = set_request_id("req-abc.123")
    try:
        async with correlated_async_client(transport=httpx.MockTransport(_echo_headers)) as http:
            body = (await http.get("https://provider.test/x")).json()
    finally:
        reset_request_id(token)
    assert body["x_request_id"] == "req-abc.123"


async def test_outgoing_call_without_a_request_still_carries_a_valid_id():
    assert get_request_id() is None
    async with correlated_async_client(transport=httpx.MockTransport(_echo_headers)) as http:
        sent = (await http.get("https://provider.test/x")).json()["x_request_id"]
    assert sent == new_request_id(sent)  # matches the allowed format


async def test_outgoing_call_keeps_an_id_the_caller_set_explicitly():
    async with correlated_async_client(transport=httpx.MockTransport(_echo_headers)) as http:
        body = (await http.get("https://provider.test/x", headers={"X-Request-ID": "mine"})).json()
    assert body["x_request_id"] == "mine"


async def test_telegram_bot_token_never_reaches_span_attributes():
    secret = "123456:SECRET-bot-token_xyz"
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))

    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True})

    http = correlated_async_client(
        base_url=f"https://api.telegram.org/bot{secret}",
        transport=httpx.MockTransport(handler),
    )
    HTTPXClientInstrumentor.instrument_client(
        http,
        tracer_provider=provider,
        request_hook=tracing._clean_span_url_async,
    )
    async with http:
        await http.post("/getMe?token=abc")

    spans = exporter.get_finished_spans()
    assert spans
    for span in spans:
        for value in span.attributes.values():
            assert secret not in str(value) and "token=abc" not in str(value)
    assert any("/bot***/getMe" in str(v) for s in spans for v in s.attributes.values())


def test_clean_url_hides_credentials_and_query():
    assert tracing.clean_url("https://api.telegram.org/bot1:abc/sendMessage?x=1#f") == (
        "https://api.telegram.org/bot***/sendMessage"
    )
    assert tracing.clean_url("https://sms.test/v1/messages") == "https://sms.test/v1/messages"


def test_event_consumer_restores_and_resets_the_request_id():
    assert get_request_id() is None
    with tracing.consume_event_trace_context({"request_id": "evt-req.1"}, "consume.test"):
        assert get_request_id() == "evt-req.1"
    assert get_request_id() is None
    with tracing.consume_event_trace_context({"request_id": "bad id!"}, "consume.test"):
        assert get_request_id() is None


async def test_published_event_carries_the_request_id():
    from uuid import uuid4

    from identity_app.modules.identity.domain.events import UserRegistered
    from identity_app.shared_kernel.infra.events.publisher import RedisEventPublisher

    class FakeRedis:
        fields: dict | None = None

        async def xadd(self, _stream, fields, **_kwargs):
            self.fields = fields
            return "1-0"

    redis = FakeRedis()
    token = set_request_id("origin-req.9")
    try:
        await RedisEventPublisher(redis).publish(UserRegistered(user_id=uuid4(), phone=None, role="user"))
    finally:
        reset_request_id(token)
    assert redis.fields["request_id"] == "origin-req.9"

    # The consumer restores the same key.
    with tracing.consume_event_trace_context({"request_id": redis.fields["request_id"]}, "consume.test"):
        assert get_request_id() == "origin-req.9"


def test_fastapi_is_instrumented_before_the_app_starts(monkeypatch):
    """Instrumenting from the lifespan yields no spans (the middleware stack is
    already built), so `main.py` instruments before serving."""
    from fastapi import FastAPI
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    from identity_app.core.settings import settings

    monkeypatch.setattr(settings, "otel_enabled", True)
    monkeypatch.setattr(settings, "otel_exporter_otlp_endpoint", "http://collector.test:4318")
    monkeypatch.setattr(tracing, "_configured", False)
    # Keep the test local: no real exporter, no global tracer provider.
    monkeypatch.setattr(tracing, "OTLPSpanExporter", lambda **_kw: InMemorySpanExporter())
    monkeypatch.setattr(tracing, "BatchSpanProcessor", lambda exporter, **_kw: SimpleSpanProcessor(exporter))
    monkeypatch.setattr(tracing.trace, "set_tracer_provider", lambda _provider: None)
    started = FastAPI()
    started.middleware_stack = started.build_middleware_stack()
    fresh = FastAPI()
    try:
        assert tracing.configure_tracing(fresh) is True
        assert getattr(fresh, "_is_instrumented_by_opentelemetry", False) is True
        monkeypatch.setattr(tracing, "_configured", False)
        tracing.configure_tracing(started)
        assert getattr(started, "_is_instrumented_by_opentelemetry", False) is False
    finally:
        FastAPIInstrumentor.uninstrument_app(fresh)
        HTTPXClientInstrumentor().uninstrument()
