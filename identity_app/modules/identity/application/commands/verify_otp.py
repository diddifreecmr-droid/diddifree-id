"""`POST /auth/otp/verify` — the only place an account becomes `active`.

This is the busiest command in the service and the one with the most ways to go
subtly wrong, so the ordering below is deliberate:

  1. reject on expiry *before* comparing the code, so an expired code answers
     `410 OTP_EXPIRED` rather than the misleading `400 OTP_INVALID`;
  2. count a failed attempt in SQL and burn the code once the ceiling is hit —
     otherwise six digits fall to a script inside the five-minute window;
  3. consume the code before issuing anything, so a replay of the same request
     cannot mint a second session;
  4. commit before returning the token.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from hmac import compare_digest

from identity_app.core.errors import ApiError
from identity_app.core.security import verify_otp_code
from identity_app.modules.identity.application.payloads import profile_payload
from identity_app.modules.identity.application.policies import OtpPolicy, ReviewOtpPolicy
from identity_app.modules.identity.application.validation import validate_phone
from identity_app.modules.identity.domain.entities import (
    RefreshToken,
    UserStatus,
    UserStatusChange,
)
from identity_app.modules.identity.domain.events import UserDeletionCancelled, UserRegistered
from identity_app.modules.identity.domain.interfaces import (
    EventPublisher,
    OtpRateLimiter,
    OtpRepository,
    ProfileCache,
    RefreshTokenRepository,
    ReviewOtpRateLimiter,
    TokenIssuer,
    UserActivityRepository,
    UserWriteRepository,
)


@dataclass
class VerifyOtp:
    otps: OtpRepository
    users: UserWriteRepository
    refresh_tokens: RefreshTokenRepository
    tokens: TokenIssuer
    events: EventPublisher
    cache: ProfileCache
    otp: OtpPolicy
    review: ReviewOtpPolicy
    activity: UserActivityRepository | None = None
    review_limiter: ReviewOtpRateLimiter | None = None
    rate_limiter: OtpRateLimiter | None = None

    async def __call__(
        self,
        *,
        phone: str | None,
        email: str | None = None,
        code: str,
        device_info: str | None = None,
    ) -> dict:
        phone = validate_phone(phone) if phone else None
        email = email.strip().lower() if email else None
        if bool(phone) == bool(email):
            raise ApiError(422, "IDENTIFIER_REQUIRED", "Exactement un téléphone ou un e-mail est requis.")
        now = datetime.now(UTC)

        # The Review branch is intentionally selected from the identity record,
        # never from a request flag. A regular account can therefore not opt
        # into static-code authentication by forging a payload field.
        user = await self.users.find_by_phone(phone) if phone else await self.users.find_by_email(email)
        if user is not None and user.is_review_account and self.review.enabled:
            return await self._verify_review_code(
                user=user,
                code=code,
                device_info=device_info,
                now=now,
            )

        otp = await self.otps.find_latest_active(phone, email)
        if otp is None:
            raise ApiError(400, "OTP_INVALID", "Le code OTP est invalide.")
        if otp.is_expired(now):
            raise ApiError(410, "OTP_EXPIRED", "Le code OTP a expiré.")

        if not verify_otp_code(code, otp.code_hash):
            attempts = await self.otps.register_attempt(otp.id)
            if attempts >= self.otp.max_attempts:
                # Burn it. Leaving a code alive after N failures would make the
                # counter decorative — the attacker just keeps going.
                await self.otps.mark_consumed(otp.id)
                await self.otps.commit()
                raise ApiError(
                    429,
                    "OTP_TOO_MANY_ATTEMPTS",
                    "Trop de tentatives. Demandez un nouveau code.",
                    {"attempts": attempts},
                )
            await self.otps.commit()
            raise ApiError(
                400,
                "OTP_INVALID",
                "Le code OTP est invalide.",
                {"attempts_remaining": self.otp.max_attempts - attempts},
            )

        await self.otps.mark_consumed(otp.id)
        if self.rate_limiter is not None:
            # The message arrived, so the next request starts from the first wait.
            await self.rate_limiter.reset(phone or email)

        if user is None:
            # Only reachable if the account was deleted between the request and
            # the verification. Account creation belongs to `/auth/register`
            # (contract §1); silently creating one here would produce users with
            # no `full_name` and bypass the 409-on-duplicate rule.
            raise ApiError(404, "USER_NOT_FOUND", "Aucun compte n'est associé à cet identifiant.")

        return await self._complete_authentication(user=user, device_info=device_info, now=now)

    async def _verify_review_code(
        self,
        *,
        user,
        code: str,
        device_info: str | None,
        now: datetime,
    ) -> dict:
        if self.review_limiter is None:
            raise ApiError(503, "REVIEW_OTP_RATE_LIMIT_UNAVAILABLE", "Connexion Review indisponible.")
        expected_code = self.review.codes.get(str(user.id))
        if expected_code is None:
            raise ApiError(
                503,
                "REVIEW_LOGIN_NOT_CONFIGURED",
                "La connexion du compte Review n'est pas configurée.",
            )
        try:
            locked_for = await self.review_limiter.lock_seconds_remaining(str(user.id))
        except RuntimeError as exc:
            raise ApiError(503, "REVIEW_OTP_RATE_LIMIT_UNAVAILABLE", "Connexion Review indisponible.") from exc
        if locked_for > 0:
            raise ApiError(
                429,
                "REVIEW_OTP_TOO_MANY_ATTEMPTS",
                "Trop de tentatives. Réessayez plus tard.",
                {"retry_after_seconds": locked_for},
            )

        if not compare_digest(code, expected_code):
            try:
                attempts, locked_for = await self.review_limiter.register_failure(
                    str(user.id),
                    max_attempts=self.review.max_attempts,
                    lock_seconds=self.review.lock_seconds,
                )
            except RuntimeError as exc:
                raise ApiError(503, "REVIEW_OTP_RATE_LIMIT_UNAVAILABLE", "Connexion Review indisponible.") from exc
            if locked_for > 0:
                raise ApiError(
                    429,
                    "REVIEW_OTP_TOO_MANY_ATTEMPTS",
                    "Trop de tentatives. Réessayez plus tard.",
                    {"retry_after_seconds": locked_for},
                )
            raise ApiError(
                400,
                "OTP_INVALID",
                "Le code OTP est invalide.",
                {"attempts_remaining": self.review.max_attempts - attempts},
            )

        try:
            await self.review_limiter.reset_failures(str(user.id))
        except RuntimeError as exc:
            raise ApiError(503, "REVIEW_OTP_RATE_LIMIT_UNAVAILABLE", "Connexion Review indisponible.") from exc
        return await self._complete_authentication(user=user, device_info=device_info, now=now)

    async def _complete_authentication(self, *, user, device_info: str | None, now: datetime) -> dict:
        if user.status == UserStatus.DELETED:
            await self.otps.commit()
            raise ApiError(410, "ACCOUNT_DELETED", "Ce compte a été définitivement supprimé.")

        if user.status == UserStatus.SUSPENDED:
            raise ApiError(403, "USER_SUSPENDED", "Ce compte est suspendu.")

        deletion_restored = False
        if user.status == UserStatus.DELETION_PENDING:
            if user.deletion_scheduled_for is None or user.deletion_scheduled_for <= now:
                await self.otps.commit()
                raise ApiError(
                    410,
                    "ACCOUNT_DELETION_EXPIRED",
                    "La période de restauration de ce compte est terminée.",
                )
            restored_status = user.deletion_previous_status
            if restored_status not in {UserStatus.ACTIVE, UserStatus.PENDING_KYC}:
                restored_status = UserStatus.ACTIVE
            user.status = restored_status
            user.deletion_requested_at = None
            user.deletion_scheduled_for = None
            user.deletion_previous_status = None
            await self.users.save(user)
            await self.users.record_status_change(
                UserStatusChange(
                    id=UserStatusChange.new_id(),
                    user_id=user.id,
                    from_status=UserStatus.DELETION_PENDING,
                    to_status=restored_status,
                    reason="Restauration après vérification OTP",
                    changed_by=None,
                    changed_at=now,
                ),
            )
            deletion_restored = True

        first_verification = user.status == UserStatus.PENDING_VERIFICATION
        if first_verification:
            # An account whose first role request is still pending review goes to
            # `pending_kyc` rather than `active` — the "pending_kyc avant active"
            # of architecture §7.5. It only applies to accounts that were never
            # active: a working account is never demoted by a pending request.
            user.status = UserStatus.PENDING_KYC if user.requested_role else UserStatus.ACTIVE
            await self.users.save(user)
            await self.users.record_status_change(
                UserStatusChange(
                    id=UserStatusChange.new_id(),
                    user_id=user.id,
                    from_status=UserStatus.PENDING_VERIFICATION,
                    to_status=user.status,
                    reason="Vérification OTP",
                    changed_by=None,  # the system, not an admin
                    changed_at=now,
                ),
            )

        raw_refresh, refresh_hash = self.tokens.new_refresh_token()
        await self.refresh_tokens.save(
            RefreshToken(
                id=RefreshToken.new_id(),
                user_id=user.id,
                token_hash=refresh_hash,
                device_info=device_info,
                expires_at=self.tokens.refresh_expiry(now),
                created_at=now,
            ),
        )
        if self.activity is not None:
            await self.activity.record(user.id, at=now)

        # Commit before handing back a token. The client uses it on its very
        # next request, which can arrive before FastAPI tears this session down;
        # the activation must already be visible or the user is rejected as
        # `pending_verification` by their own fresh token.
        await self.users.commit()

        await self.cache.invalidate_user(user.id)

        if first_verification:
            # Emitted once per account, not on every login — Wallet creating a
            # second wallet for a returning user would be a real bug.
            await self.events.publish(
                UserRegistered(user_id=user.id, phone=user.phone, role=user.role.value),
            )
        if deletion_restored:
            await self.events.publish(
                UserDeletionCancelled(
                    user_id=user.id,
                    phone=user.phone,
                    role=user.role.value,
                    restored_status=user.status.value,
                ),
            )

        access_token = self.tokens.issue_access_token(
            user_id=user.id,
            role=user.role.value,
            status=user.status.value,
            is_review_account=user.is_review_account,
        )
        return {
            "access_token": access_token,
            "refresh_token": raw_refresh,
            "user": profile_payload(user),
        }
