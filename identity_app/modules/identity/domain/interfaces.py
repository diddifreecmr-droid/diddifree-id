"""Ports the identity module needs from the outside world.

Protocols live in `domain/` because they describe WHAT is needed, never HOW.
Any implementation satisfying them is interchangeable — which is the concrete
mechanism behind the architecture's promise that swapping the read side for a
PostgreSQL read replica later is "a change of implementation, not a rewrite".

The read/write split is the CQRS decision made visible in the type system: a
command receives `UserWriteRepository`, a query receives `UserReadRepository`,
and neither can reach the other's methods by accident.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Protocol
from uuid import UUID

from identity_app.modules.identity.domain.capabilities import Capability
from identity_app.modules.identity.domain.contact_link import ContactLinkChallenge
from identity_app.modules.identity.domain.entities import (
    OtpCode,
    RefreshToken,
    User,
    UserReviewAccountChange,
    UserRoleChange,
    UserStatusChange,
)
from identity_app.modules.identity.domain.events import DomainEvent
from identity_app.modules.identity.domain.service_client import ServiceClient


class UserWriteRepository(Protocol):
    """Write side — transactional, always reads fresh, never from cache."""

    async def save(self, user: User) -> User:
        """INSERT or UPDATE the user row."""
        ...

    async def find_by_id(self, user_id: UUID) -> User | None: ...

    async def find_by_phone(self, phone: str) -> User | None: ...

    async def find_by_email(self, email: str) -> User | None: ...

    async def record_status_change(self, change: UserStatusChange) -> None:
        """Append to `identity.user_status_history`. Part of the same
        transaction as the status write it documents — an audit trail that can
        disagree with the row it audits is worse than none."""
        ...

    async def record_role_change(self, change: UserRoleChange) -> None:
        """Append to `identity.user_role_history` — role grants and KYC
        refusals alike, with the caller's `reason`."""
        ...

    async def record_review_account_change(self, change: UserReviewAccountChange) -> None:
        """Append the review-account decision to its immutable audit trail."""
        ...

    async def commit(self) -> None:
        """Make pending writes visible to other connections now, rather than at
        request teardown. See `core.database.get_session` for why that matters."""
        ...


class UserReadRepository(Protocol):
    """Read side — no writes, no transactions to hold open."""

    async def get_by_id(self, user_id: UUID) -> User | None: ...

    async def get_by_phone(self, phone: str) -> User | None: ...

    async def list_users(
        self,
        *,
        role: str | None,
        status: str | None,
        pending_kyc: bool,
        created_since: datetime | None,
        page: int,
        page_size: int,
    ) -> tuple[list[User], int]:
        """Return one page of users and the total count matching the filters."""
        ...


class CapabilityReadRepository(Protocol):
    async def list_for_user(self, user_id: UUID) -> list[Capability]: ...


class CapabilityWriteRepository(Protocol):
    async def get(self, user_id: UUID, service: str, capability_type: str) -> Capability | None: ...

    async def has_access_event(self, user_id: UUID, service: str, capability_type: str, event_id: str) -> bool: ...

    async def upsert(
        self,
        *,
        user_id: UUID,
        service: str,
        capability_type: str,
        access_status: str | None = None,
        operational_status: str | None = None,
        status_source: str | None = None,
        actions: list[str] | None = None,
        projection_version: int | None = None,
        last_event_id: str | None = None,
        first_enabled_at: datetime | None = None,
        last_access_event_id: str | None = None,
        access_reason: str | None = None,
    ) -> Capability: ...

    async def record_access_change(
        self,
        *,
        user_id: UUID,
        service: str,
        capability_type: str,
        from_status: str | None,
        to_status: str,
        reason: str,
        event_id: str,
    ) -> None: ...

    async def set_first_enabled_at(
        self, user_id: UUID, service: str, capability_type: str, first_enabled_at: datetime
    ) -> Capability: ...

    async def commit(self) -> None: ...


class UserActivityRepository(Protocol):
    async def record(self, user_id: UUID, *, at: datetime | None = None) -> None:
        """Record authenticated activity in the current reporting day."""
        ...


class OtpRepository(Protocol):
    async def save(self, otp: OtpCode) -> OtpCode: ...

    async def find_latest_active(self, phone: str | None, email: str | None) -> OtpCode | None:
        """Newest OTP for one identifier that has not been consumed. Expiry is checked
        by the caller so it can answer `410 OTP_EXPIRED` rather than the
        indistinguishable `400 OTP_INVALID`."""
        ...

    async def register_attempt(self, otp_id: UUID) -> int:
        """Increment and return the attempt counter for a failed verification."""
        ...

    async def mark_consumed(self, otp_id: UUID) -> None:
        """Idempotent — a second call on a consumed OTP is a no-op."""
        ...

    async def commit(self) -> None: ...


class ContactLinkChallengeRepository(Protocol):
    async def save(self, challenge: ContactLinkChallenge) -> ContactLinkChallenge: ...

    async def find_latest_active(
        self,
        user_id: UUID,
        contact_type: str,
        target: str,
    ) -> ContactLinkChallenge | None: ...

    async def register_attempt(self, challenge_id: UUID) -> int: ...

    async def mark_consumed(self, challenge_id: UUID) -> None: ...

    async def commit(self) -> None: ...


class RefreshTokenRepository(Protocol):
    async def save(self, token: RefreshToken) -> RefreshToken: ...

    async def find_by_hash(self, token_hash: str) -> RefreshToken | None: ...

    async def revoke(self, token_id: UUID) -> None: ...

    async def revoke_all_for_user(self, user_id: UUID) -> int:
        """Revoke every live token of a user. Returns how many were revoked."""
        ...

    async def commit(self) -> None: ...


class ServiceClientRepository(Protocol):
    async def find_by_client_id(self, client_id: str) -> ServiceClient | None: ...

    async def list_clients(self) -> list[ServiceClient]: ...

    async def update_client(
        self,
        client_id: str,
        *,
        allowed_audiences: list[str] | None = None,
        allowed_scopes: list[str] | None = None,
        active: bool | None = None,
    ) -> ServiceClient | None: ...

    async def rotate_secret(self, client_id: str, *, secret_hash: str) -> ServiceClient | None: ...


class ProfileCache(Protocol):
    """Read-through cache for user profiles. Queries only — a command that read
    a cached profile before writing could persist a stale row."""

    async def get_user(self, user_id: UUID) -> User | None: ...

    async def set_user(self, user: User) -> None: ...

    async def invalidate_user(self, user_id: UUID) -> None: ...


class EventPublisher(Protocol):
    async def publish(self, event: DomainEvent) -> None: ...


class OtpDeliveryRejected(RuntimeError):
    """The transport rejected this destination without being generally down."""


class WhatsAppNumberNotFound(OtpDeliveryRejected):
    """The WhatsApp transport reports that the destination number does not exist."""


class OtpSender(Protocol):
    async def send(
        self,
        phone: str | None,
        code: str,
        channel: str | None = None,
        email: str | None = None,
    ) -> None:
        """Deliver the plaintext code. The code is never stored in clear, so
        this is the only moment it exists outside the user's device."""
        ...


class OtpDeliveryUncertain(RuntimeError):
    """The provider did not answer: the message may have left."""


class OtpRateLimiter(Protocol):
    """Per-identifier cooldown and per-IP allowance for OTP requests."""

    async def reserve(self, identifier: str, channel: str, cooldown_seconds: int) -> int: ...

    async def confirm_sent(self, identifier: str, cooldown_seconds: int) -> int: ...

    async def release(self, identifier: str) -> None: ...

    async def mark_failed(self, identifier: str, channel: str, cooldown_seconds: int) -> None: ...

    async def reset(self, identifier: str) -> None: ...

    async def hit_ip(self, ip: str) -> bool: ...


class ReviewOtpRateLimiter(Protocol):
    """Online-guessing guard for the long-lived Review static code."""

    async def lock_seconds_remaining(self, user_id: str) -> int: ...

    async def register_failure(self, user_id: str, *, max_attempts: int, lock_seconds: int) -> tuple[int, int]: ...

    async def reset_failures(self, user_id: str) -> None: ...


class IdentitySummaryRepository(Protocol):
    async def identity_summary(
        self,
        *,
        day_start: datetime,
        day_end: datetime,
        activity_day: date,
        activity_month_start: date,
        activity_month_end: date,
    ) -> dict[str, int]: ...


class TokenIssuer(Protocol):
    """Issues and describes tokens. Implemented by `infra.token_service.TokenService`."""

    def issue_access_token(
        self,
        *,
        user_id: UUID,
        role: str,
        status: str,
        is_review_account: bool = False,
        lifetime_minutes: int | None = None,
    ) -> str: ...

    def issue_service_token(
        self,
        *,
        service_name: str,
        client_id: str,
        audience: str,
        scopes: tuple[str, ...],
        lifetime_seconds: int,
    ) -> str: ...

    def new_refresh_token(self) -> tuple[str, str]: ...

    def refresh_expiry(self, now: datetime | None = None) -> datetime: ...

    def jwks(self) -> dict: ...
