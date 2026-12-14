"""`POST /auth/otp/request` — mint a code and send it."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from secrets import randbelow

from identity_app.core.errors import ApiError
from identity_app.core.security import hash_otp_code
from identity_app.modules.identity.application.otp_send_slot import OtpSendSlot
from identity_app.modules.identity.application.policies import OtpPolicy, ReviewOtpPolicy
from identity_app.modules.identity.application.validation import validate_phone
from identity_app.modules.identity.domain.entities import OtpCode
from identity_app.modules.identity.domain.interfaces import (
    OtpRateLimiter,
    OtpRepository,
    OtpSender,
    UserWriteRepository,
)


@dataclass
class RequestOtp:
    otps: OtpRepository
    users: UserWriteRepository
    sender: OtpSender
    rate_limiter: OtpRateLimiter
    otp: OtpPolicy
    review: ReviewOtpPolicy

    async def __call__(
        self,
        *,
        phone: str | None,
        email: str | None = None,
        channel: str | None = None,
        client_ip: str | None = None,
    ) -> dict:
        phone = validate_phone(phone) if phone else None
        email = email.strip().lower() if email else None
        if bool(phone) == bool(email):
            raise ApiError(422, "IDENTIFIER_REQUIRED", "Exactement un téléphone ou un e-mail est requis.")
        identifier = phone or email

        if client_ip and not await self.rate_limiter.hit_ip(client_ip):
            raise ApiError(
                429,
                "OTP_RATE_LIMITED",
                "Trop de demandes depuis cette adresse. Réessayez plus tard.",
                {"retry_after_seconds": self.otp.rate_limit_seconds},
            )

        selected_channel = channel or self.otp.provider
        if selected_channel == "smtp":
            selected_channel = "email"
        if selected_channel == "telegram" and phone is None:
            raise ApiError(422, "TELEGRAM_REQUIRES_PHONE", "Telegram nécessite un numéro de téléphone.")
        if selected_channel == "whatsapp" and phone is None:
            raise ApiError(422, "WHATSAPP_REQUIRES_PHONE", "WhatsApp nécessite un numéro de téléphone.")
        if selected_channel == "sms" and phone is None:
            raise ApiError(422, "SMS_REQUIRES_PHONE", "SMS nécessite un numéro de téléphone.")

        slot = OtpSendSlot(self.rate_limiter, identifier, selected_channel, self.otp.rate_limit_seconds)
        async with slot:
            user = await self.users.find_by_phone(phone) if phone else await self.users.find_by_email(email)
            # A final tombstone must behave like an unknown identifier. This keeps
            # the endpoint's anti-enumeration contract and avoids sending OTPs to a
            # contact that was deliberately erased.
            if user is not None and user.status.value == "deleted":
                user = None
            # The response is identical whether or not the identifier is known. Any
            # difference here — a 404, a different delay, another error code —
            # turns this endpoint into an oracle for "is this person a DiddiFree
            # user", which is exactly the kind of question an attacker asks first.
            # A caller who requests a code for an unknown identifier simply never
            # receives one, and `verify` answers the usual `400 OTP_INVALID`.
            if user is None:
                # Unknown identifiers climb the same ladder, or the wait would tell them apart.
                wait = await slot.sent()
            elif user.is_review_account and self.review.enabled:
                # A Review code is configured out-of-band in Portainer. Do not
                # create a database OTP, deliver a message or log its value.
                if str(user.id) not in self.review.codes:
                    raise ApiError(
                        503,
                        "REVIEW_LOGIN_NOT_CONFIGURED",
                        "La connexion du compte Review n'est pas configurée.",
                    )
                slot.keep()
                return {
                    "expires_in_seconds": 0,
                    "retry_after_seconds": self.otp.rate_limit_seconds,
                    "channel": "review",
                }
            else:
                if selected_channel == "email" and not user.email:
                    raise ApiError(
                        409,
                        "EMAIL_NOT_CONFIGURED",
                        "Ajoutez une adresse e-mail avant de demander un code par e-mail.",
                    )
                now = datetime.now(UTC)
                code = f"{randbelow(1_000_000):06d}"
                await self.otps.save(
                    OtpCode(
                        id=OtpCode.new_id(),
                        phone=phone,
                        email=email,
                        code_hash=hash_otp_code(code),
                        expires_at=now + timedelta(seconds=self.otp.code_lifetime_seconds),
                        created_at=now,
                    ),
                )
                # Commit before the code leaves the process: the user can submit it
                # the instant the message arrives, and `verify_otp` runs on another
                # session that must already see this row.
                await self.otps.commit()
                wait = await slot.deliver(self.sender, phone, code, email)

        return {
            "expires_in_seconds": self.otp.code_lifetime_seconds,
            "retry_after_seconds": wait,
            "channel": selected_channel,
        }
