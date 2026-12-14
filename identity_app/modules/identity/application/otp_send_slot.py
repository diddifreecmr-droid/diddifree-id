"""The right to send one OTP: reserved before the send, settled by its outcome."""

from __future__ import annotations

from dataclasses import dataclass

from identity_app.core.errors import ApiError
from identity_app.modules.identity.domain.interfaces import (
    OtpDeliveryUncertain,
    OtpRateLimiter,
    OtpSender,
    WhatsAppNumberNotFound,
)


@dataclass
class OtpSendSlot:
    """`async with` it around everything between "may I send?" and the answer.

    Leaving the block without having sent, kept or refused gives the
    reservation back.
    """

    limiter: OtpRateLimiter
    identifier: str
    channel: str
    cooldown_seconds: int
    settled: bool = False

    async def __aenter__(self) -> OtpSendSlot:
        remaining = await self.limiter.reserve(self.identifier, self.channel, self.cooldown_seconds)
        if remaining > 0:
            raise ApiError(
                429,
                "OTP_RATE_LIMITED",
                "Veuillez attendre avant de redemander un code.",
                {"retry_after_seconds": remaining},
            )
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        if not self.settled:
            await self.limiter.release(self.identifier)

    def keep(self) -> None:
        """Keep the first wait without counting a send (Review accounts)."""
        self.settled = True

    async def sent(self) -> int:
        """Count one send and return the wait before the next one."""
        wait = await self.limiter.confirm_sent(self.identifier, self.cooldown_seconds)
        self.settled = True
        return wait

    async def _refused(self) -> None:
        await self.limiter.mark_failed(self.identifier, self.channel, self.cooldown_seconds)
        self.settled = True

    async def deliver(self, sender: OtpSender, phone: str | None, code: str, email: str | None) -> int:
        try:
            await sender.send(phone, code, self.channel, email)
        except WhatsAppNumberNotFound as exc:
            await self._refused()
            raise ApiError(422, "WHATSAPP_NUMBER_NOT_FOUND", "Ce numéro n'existe pas sur WhatsApp.") from exc
        except RuntimeError as exc:
            if isinstance(exc, OtpDeliveryUncertain):
                wait = await self.sent()
            else:
                await self._refused()
                wait = self.cooldown_seconds
            raise ApiError(
                502,
                "OTP_PROVIDER_UNAVAILABLE",
                "Le service d'envoi OTP est momentanément indisponible. Réessayez plus tard.",
                {"retry_after_seconds": wait},
            ) from exc
        return await self.sent()
