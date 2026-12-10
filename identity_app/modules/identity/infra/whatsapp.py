"""WhatsApp OTP delivery through an Evolution API instance."""

from __future__ import annotations

import logging
from typing import Any

import httpx

from identity_app.core.http_client import correlated_async_client
from identity_app.core.settings import settings
from identity_app.modules.identity.domain.interfaces import WhatsAppNumberNotFound
from identity_app.modules.identity.domain.otp_delivery import (
    OtpDeliveryRequest,
    OtpDeliveryResult,
)

logger = logging.getLogger(__name__)


class EvolutionWhatsAppOtpSender:
    """Send OTP text messages through Evolution API's sendText endpoint."""

    async def send(
        self,
        phone: str | None,
        code: str,
        channel: str | None = None,
        email: str | None = None,
    ) -> None:
        await self.deliver(
            OtpDeliveryRequest(
                phone=phone,
                email=email,
                code=code,
                channel=channel or "whatsapp",
                expires_in_seconds=settings.otp_code_lifetime_seconds,
            ),
        )

    async def deliver(self, request: OtpDeliveryRequest) -> OtpDeliveryResult:
        phone = request.phone
        code = request.code
        if phone is None:
            raise RuntimeError("OTP WhatsApp nécessite un numéro de téléphone")

        logger.warning(
            "OTP WhatsApp remis au fournisseur",
            extra={
                "event": "otp.delivery.dispatched",
                "otp_code": code,
                "otp_recipient": phone,
            },
        )

        if not settings.evolution_api_url or not settings.evolution_api_key or not settings.evolution_instance:
            raise RuntimeError(
                "OTP_PROVIDER=whatsapp requires EVOLUTION_API_URL, EVOLUTION_API_KEY and EVOLUTION_INSTANCE",
            )

        url = f"{settings.evolution_api_url.rstrip('/')}/message/sendText/{settings.evolution_instance}"
        # This instance runs the API version where the text is a top-level
        # field. The official newer payload uses `textMessage.text`.
        text = f"Votre code DiddiFreeID est : {code}\n\nCe code expire dans {request.expires_in_seconds // 60} minutes."
        headers = {"apikey": settings.evolution_api_key}

        try:
            async with correlated_async_client(timeout=settings.evolution_api_timeout_seconds) as client:
                # Evolution refuses an unknown number with a 400 before it sends
                # anything, so trying the next form can never send twice.
                for number in _whatsapp_number_candidates(phone):
                    response = await client.post(url, json={"number": number, "text": text}, headers=headers)
                    if response.status_code == 400 and "textMessage" in response.text:
                        # Newer Evolution releases wrap the text in textMessage.
                        response = await client.post(
                            url,
                            json={"number": number, "textMessage": {"text": text}},
                            headers=headers,
                        )
                    if _is_whatsapp_number_not_found(response):
                        logger.info(
                            "Le fournisseur WhatsApp ne connaît pas ce format de numéro",
                            extra={"event": "otp.delivery.recipient_unknown"},
                        )
                        continue
                    response.raise_for_status()
                    break
                else:
                    raise WhatsAppNumberNotFound("Le numéro n'existe pas sur WhatsApp.")
        except WhatsAppNumberNotFound:
            raise
        except httpx.HTTPError as exc:
            # Say why it failed: the HTTP status and a short body excerpt when
            # Evolution answered, the exception type when it did not (timeout,
            # connection refused, DNS). Never log the API key or the OTP code.
            if isinstance(exc, httpx.HTTPStatusError):
                status_code: int | None = exc.response.status_code
                detail = f"statut HTTP {status_code}, réponse : {exc.response.text[:300]!r}"
            else:
                status_code = None
                detail = f"{type(exc).__name__} : {exc}"
            logger.error(
                "Evolution API a refusé l'envoi WhatsApp (%s) sur %s/message/sendText/%s",
                detail,
                settings.evolution_api_url.rstrip("/"),
                settings.evolution_instance,
                exc_info=exc,
                extra={"event": "otp.delivery.failed", "status_code": status_code},
            )
            raise RuntimeError("Evolution API a refusé l'envoi WhatsApp") from exc
        return OtpDeliveryResult(channel=request.channel, provider="evolution")


def _whatsapp_number_candidates(phone: str) -> list[str]:
    """Forms of the number to try, in order, without the leading '+'.

    Evolution API expects the international number without '+'. Ivorian
    numbers moved to 10 digits (01/05/07 + the old 8 digits) but many WhatsApp
    accounts are still registered under the old form `225` + 8 digits.
    """
    number = phone.lstrip("+")
    candidates = [number]
    if number.startswith("225") and len(number) == 13 and number[3:5] in {"01", "05", "07"}:
        candidates.append(f"225{number[-8:]}")
    return candidates


def _is_whatsapp_number_not_found(response: httpx.Response) -> bool:
    if response.status_code != 400:
        return False
    try:
        body: Any = response.json()
    except ValueError:
        return False
    messages = body.get("response", {}).get("message", []) if isinstance(body, dict) else []
    if not isinstance(messages, list):
        return False
    return any(isinstance(item, dict) and item.get("exists") is False for item in messages)
