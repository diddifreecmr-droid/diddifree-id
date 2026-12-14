"""OTP sends are spaced 60 s, 2 min, 5 min, 1 h, then 24 h per identifier."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from tests.conftest import API


@pytest.fixture
def cooldown(monkeypatch):
    from identity_app.core.settings import settings

    monkeypatch.setattr(settings, "otp_rate_limit_seconds", 60)
    return 60


@pytest.fixture
def delivery(monkeypatch):
    """Control what the local sender does: succeed, refuse, or time out."""
    from identity_app.modules.identity.domain.otp_delivery import OtpDeliveryResult
    from identity_app.modules.identity.infra.sms_adapter import LoggingOtpSender
    from identity_app.modules.identity.infra.whatsapp import EvolutionWhatsAppOtpSender

    class Delivery:
        mode = "ok"
        delay = 0.0
        codes: list[str] = []

    state = Delivery()
    state.codes = []

    async def deliver(_sender, request):  # noqa: ANN001
        await asyncio.sleep(state.delay)
        if state.mode == "refused":
            raise RuntimeError("refused")
        state.codes.append(request.code)
        if state.mode == "timeout":
            raise RuntimeError("no answer") from httpx.ReadTimeout("no answer")
        return OtpDeliveryResult(channel=request.channel, provider="test")

    async def deliver_whatsapp(_sender, request):  # noqa: ANN001
        return OtpDeliveryResult(channel=request.channel, provider="test")

    monkeypatch.setattr(LoggingOtpSender, "deliver", deliver)
    monkeypatch.setattr(EvolutionWhatsAppOtpSender, "deliver", deliver_whatsapp)
    return state


async def _account(client, phone_factory) -> str:
    phone = phone_factory()
    await client.post(f"{API}/auth/register", json={"phone": phone})
    return phone


async def _ask(client, phone: str, channel: str | None = None) -> httpx.Response:
    body = {"phone": phone} if channel is None else {"phone": phone, "channel": channel}
    return await client.post(f"{API}/auth/otp/request", json=body)


async def _let_cooldown_expire(phone: str) -> None:
    from identity_app.main import app

    await app.state.redis.delete(f"identity:otp:cooldown:{phone}")


async def test_the_wait_grows_with_each_send(client, phone_factory, cooldown, delivery):
    phone = await _account(client, phone_factory)

    waits = []
    for _ in range(5):
        response = await _ask(client, phone)
        assert response.status_code == 200, response.text
        waits.append(response.json()["retry_after_seconds"])
        await _let_cooldown_expire(phone)

    assert waits == [60, 120, 300, 3600, 86400]


async def test_the_429_tells_how_long_is_left(client, phone_factory, cooldown, delivery):
    phone = await _account(client, phone_factory)
    await _ask(client, phone)
    await _let_cooldown_expire(phone)
    await _ask(client, phone)

    response = await _ask(client, phone)

    assert response.status_code == 429
    assert 60 < response.json()["error"]["details"]["retry_after_seconds"] <= 120


async def test_a_double_click_sends_only_one_code(client, phone_factory, cooldown, delivery):
    phone = await _account(client, phone_factory)
    delivery.delay = 0.2

    first, second = await asyncio.gather(_ask(client, phone), _ask(client, phone))

    assert sorted([first.status_code, second.status_code]) == [200, 429]
    assert len(delivery.codes) == 1


async def test_a_refused_send_blocks_only_that_channel(client, phone_factory, cooldown, delivery):
    phone = await _account(client, phone_factory)
    delivery.mode = "refused"

    failed = await _ask(client, phone)
    again = await _ask(client, phone)
    other = await _ask(client, phone, "whatsapp")

    assert failed.status_code == 502
    assert failed.json()["error"]["details"]["retry_after_seconds"] == 60
    assert again.status_code == 429
    assert other.status_code == 200, other.text
    # The refused attempt did not use a step of the ladder.
    assert other.json()["retry_after_seconds"] == 60


async def test_a_timeout_counts_as_sent(client, phone_factory, cooldown, delivery):
    phone = await _account(client, phone_factory)
    delivery.mode = "timeout"

    failed = await _ask(client, phone)
    other = await _ask(client, phone, "whatsapp")

    assert failed.status_code == 502
    assert other.status_code == 429


async def test_a_correct_code_resets_the_ladder(client, phone_factory, cooldown, delivery):
    phone = await _account(client, phone_factory)
    for _ in range(3):
        await _let_cooldown_expire(phone)
        await _ask(client, phone)

    verified = await client.post(f"{API}/auth/otp/verify", json={"phone": phone, "code": delivery.codes[-1]})
    assert verified.status_code == 200, verified.text
    response = await _ask(client, phone)

    assert response.status_code == 200, response.text
    assert response.json()["retry_after_seconds"] == 60


async def test_an_unknown_number_climbs_the_same_ladder(client, phone_factory, cooldown):
    phone = phone_factory()

    first = await _ask(client, phone)
    await _let_cooldown_expire(phone)
    second = await _ask(client, phone)

    assert [first.json()["retry_after_seconds"], second.json()["retry_after_seconds"]] == [60, 120]
