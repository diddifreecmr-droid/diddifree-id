from __future__ import annotations

import httpx
import pytest

from identity_app.core.settings import settings
from identity_app.modules.identity.domain.interfaces import WhatsAppNumberNotFound
from identity_app.modules.identity.infra import whatsapp


class FakeResponse:
    status_code = 201
    text = ""

    def raise_for_status(self) -> None:
        return None


class FakeAsyncClient:
    calls: list[dict] = []

    def __init__(self, *, timeout: int, **_kwargs: object) -> None:
        self.timeout = timeout

    async def __aenter__(self) -> FakeAsyncClient:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def post(self, url: str, *, json: dict, headers: dict) -> FakeResponse:
        self.calls.append({"url": url, "json": json, "headers": headers, "timeout": self.timeout})
        return FakeResponse()


class FakeNumberNotFoundResponse:
    status_code = 400
    text = (
        '{"status":400,"error":"Bad Request","response":{"message":['
        '{"exists":false,"jid":"2250777527065@s.whatsapp.net","number":"2250777527065"}]}}'
    )

    def json(self) -> dict:
        return {
            "status": 400,
            "error": "Bad Request",
            "response": {
                "message": [
                    {
                        "exists": False,
                        "jid": "2250777527065@s.whatsapp.net",
                        "number": "2250777527065",
                    },
                ],
            },
        }

    def raise_for_status(self) -> None:
        raise AssertionError("number-not-found responses should be handled before raise_for_status")


class FakeNumberNotFoundAsyncClient(FakeAsyncClient):
    async def post(self, url: str, *, json: dict, headers: dict) -> FakeNumberNotFoundResponse:
        self.calls.append({"url": url, "json": json, "headers": headers, "timeout": self.timeout})
        return FakeNumberNotFoundResponse()


async def test_evolution_sender_posts_otp_to_instance(monkeypatch):
    FakeAsyncClient.calls = []
    monkeypatch.setattr(whatsapp.httpx, "AsyncClient", FakeAsyncClient)
    monkeypatch.setattr(settings, "evolution_api_url", "https://evolution.test/")
    monkeypatch.setattr(settings, "evolution_api_key", "test-evolution-key")
    monkeypatch.setattr(settings, "evolution_instance", "diddi-staging")
    monkeypatch.setattr(settings, "evolution_api_timeout_seconds", 7)
    await whatsapp.EvolutionWhatsAppOtpSender().send("+2250700000000", "482913", "whatsapp")

    assert FakeAsyncClient.calls == [
        {
            "url": "https://evolution.test/message/sendText/diddi-staging",
            "json": {
                "number": "2250700000000",
                "text": "Votre code DiddiFreeID est : 482913\n\nCe code expire dans 5 minutes.",
            },
            "headers": {"apikey": "test-evolution-key"},
            "timeout": 7,
        },
    ]


async def test_evolution_sender_raises_number_not_found(monkeypatch):
    FakeAsyncClient.calls = []
    monkeypatch.setattr(whatsapp.httpx, "AsyncClient", FakeNumberNotFoundAsyncClient)
    monkeypatch.setattr(settings, "evolution_api_url", "https://evolution.test/")
    monkeypatch.setattr(settings, "evolution_api_key", "test-evolution-key")
    monkeypatch.setattr(settings, "evolution_instance", "diddi-staging")

    with pytest.raises(WhatsAppNumberNotFound):
        await whatsapp.EvolutionWhatsAppOtpSender().send("+2250777527065", "482913", "whatsapp")


class FakeServerErrorResponse:
    status_code = 401
    text = '{"status":401,"error":"Unauthorized","response":{"message":"Unauthorized"}}'

    def json(self) -> dict:
        return {"status": 401}

    def raise_for_status(self) -> None:
        request = httpx.Request("POST", "https://evolution.test/message/sendText/diddi-staging")
        raise httpx.HTTPStatusError(
            "401", request=request, response=httpx.Response(401, text=self.text, request=request)
        )


class FakeServerErrorAsyncClient(FakeAsyncClient):
    async def post(self, url: str, *, json: dict, headers: dict) -> FakeServerErrorResponse:
        return FakeServerErrorResponse()


class FakeConnectErrorAsyncClient(FakeAsyncClient):
    async def post(self, url: str, *, json: dict, headers: dict) -> FakeResponse:
        raise httpx.ConnectError("connection refused")


def _configure(monkeypatch) -> None:
    monkeypatch.setattr(settings, "evolution_api_url", "https://evolution.test/")
    monkeypatch.setattr(settings, "evolution_api_key", "secret-evolution-key")
    monkeypatch.setattr(settings, "evolution_instance", "diddi-staging")


async def test_evolution_failure_logs_http_status_and_body(monkeypatch, caplog):
    monkeypatch.setattr(whatsapp.httpx, "AsyncClient", FakeServerErrorAsyncClient)
    _configure(monkeypatch)

    with caplog.at_level("ERROR"), pytest.raises(RuntimeError):
        await whatsapp.EvolutionWhatsAppOtpSender().send("+2250700000000", "482913", "whatsapp")

    record = next(r for r in caplog.records if getattr(r, "event", None) == "otp.delivery.failed")
    message = record.getMessage()
    assert record.status_code == 401
    assert "statut HTTP 401" in message
    assert "Unauthorized" in message
    assert "evolution.test/message/sendText/diddi-staging" in message
    assert "secret-evolution-key" not in message
    assert "482913" not in message


async def test_evolution_failure_logs_exception_type_without_response(monkeypatch, caplog):
    monkeypatch.setattr(whatsapp.httpx, "AsyncClient", FakeConnectErrorAsyncClient)
    _configure(monkeypatch)

    with caplog.at_level("ERROR"), pytest.raises(RuntimeError):
        await whatsapp.EvolutionWhatsAppOtpSender().send("+2250700000000", "482913", "whatsapp")

    record = next(r for r in caplog.records if getattr(r, "event", None) == "otp.delivery.failed")
    assert record.status_code is None
    assert "ConnectError" in record.getMessage()


class FakeKnownNumbersAsyncClient(FakeAsyncClient):
    """Accepts only the numbers in `known`; Evolution refuses others with a 400."""

    known: set[str] = set()

    async def post(self, url: str, *, json: dict, headers: dict) -> FakeResponse | FakeNumberNotFoundResponse:
        self.calls.append({"url": url, "json": json, "headers": headers, "timeout": self.timeout})
        return FakeResponse() if json["number"] in self.known else FakeNumberNotFoundResponse()


def _use_known_numbers(monkeypatch, known: set[str]) -> None:
    FakeKnownNumbersAsyncClient.calls = []
    FakeKnownNumbersAsyncClient.known = known
    monkeypatch.setattr(whatsapp.httpx, "AsyncClient", FakeKnownNumbersAsyncClient)
    _configure(monkeypatch)


async def test_ivorian_number_falls_back_to_legacy_whatsapp_format(monkeypatch):
    _use_known_numbers(monkeypatch, {"22575549016"})

    await whatsapp.EvolutionWhatsAppOtpSender().send("+2250575549016", "482913", "whatsapp")

    assert [c["json"]["number"] for c in FakeKnownNumbersAsyncClient.calls] == ["2250575549016", "22575549016"]


async def test_ivorian_number_in_new_format_is_sent_once(monkeypatch):
    _use_known_numbers(monkeypatch, {"2250575549016"})

    await whatsapp.EvolutionWhatsAppOtpSender().send("+2250575549016", "482913", "whatsapp")

    assert [c["json"]["number"] for c in FakeKnownNumbersAsyncClient.calls] == ["2250575549016"]


async def test_ivorian_number_unknown_in_both_formats_is_not_found(monkeypatch):
    _use_known_numbers(monkeypatch, set())

    with pytest.raises(WhatsAppNumberNotFound):
        await whatsapp.EvolutionWhatsAppOtpSender().send("+2250575549016", "482913", "whatsapp")

    assert [c["json"]["number"] for c in FakeKnownNumbersAsyncClient.calls] == ["2250575549016", "22575549016"]


async def test_other_country_number_is_not_retried(monkeypatch):
    _use_known_numbers(monkeypatch, set())

    with pytest.raises(WhatsAppNumberNotFound):
        await whatsapp.EvolutionWhatsAppOtpSender().send("+33612345678", "482913", "whatsapp")

    assert [c["json"]["number"] for c in FakeKnownNumbersAsyncClient.calls] == ["33612345678"]
