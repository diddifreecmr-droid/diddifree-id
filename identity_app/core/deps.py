"""FastAPI dependencies — the single place where abstractions meet concretions.

Routers never construct a repository or a command themselves; they declare what
they need and this module wires it. That indirection is what makes the ports in
`domain/interfaces.py` more than decoration: swapping an implementation is an
edit here, not a sweep through the routers.

Note the shape of the wiring: a command factory only ever receives write
repositories, a query factory only read ones. The CQRS rule is enforced by
what is available, not by remembering to follow it.
"""

# NOTE: deliberately no `from __future__ import annotations`. FastAPI reads the
# runtime annotations of dependency functions; under PEP 563 the `Request`
# parameters below arrive as the string "Request", which FastAPI cannot
# recognise as the ASGI request and instead treats as a required query
# parameter — producing `422 missing query.request` on every dependent route.

from fastapi import Depends, Request
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from identity_app.core.database import get_session
from identity_app.core.redis import get_redis  # noqa: F401 — re-exported
from identity_app.core.settings import settings
from identity_app.modules.identity.application.commands import (
    ChangeReviewAccount,
    ChangeRole,
    ChangeStatus,
    CorrectCapabilityFirstEnabledAt,
    DecideKyc,
    IssueServiceToken,
    Logout,
    RefreshAccessToken,
    RegisterUser,
    RequestAccountDeletion,
    RequestCapability,
    RequestContactLinkOtp,
    RequestOtp,
    UpdateCapabilityAccess,
    UpdateCapabilityAccessByService,
    UpdateCapabilityProjection,
    UpdateProfile,
    VerifyContactLinkOtp,
    VerifyOtp,
)
from identity_app.modules.identity.application.policies import OtpPolicy, ReviewOtpPolicy
from identity_app.modules.identity.application.queries import (
    GetCommsUserPhone,
    GetCurrentUserProfile,
    GetIdentitySummary,
    GetJwks,
    GetMyCapabilities,
    GetSupportUserContext,
    GetUserById,
    ListUsers,
)
from identity_app.modules.identity.domain.interfaces import OtpSender
from identity_app.modules.identity.infra.cache import RedisProfileCache
from identity_app.modules.identity.infra.otp_router import OtpSenderRouter
from identity_app.modules.identity.infra.rate_limiter import RedisOtpRateLimiter, RedisReviewStaticOtpRateLimiter
from identity_app.modules.identity.infra.read_repository import (
    SqlAlchemyCapabilityReadRepository,
    SqlAlchemyUserReadRepository,
)
from identity_app.modules.identity.infra.service_client_repository import SqlAlchemyServiceClientRepository
from identity_app.modules.identity.infra.token_service import TokenService
from identity_app.modules.identity.infra.write_repository import (
    SqlAlchemyCapabilityWriteRepository,
    SqlAlchemyContactLinkChallengeRepository,
    SqlAlchemyOtpRepository,
    SqlAlchemyRefreshTokenRepository,
    SqlAlchemyUserActivityWriteRepository,
    SqlAlchemyUserWriteRepository,
)
from identity_app.shared_kernel.infra.events.publisher import RedisEventPublisher

# --- sessions & shared resources -------------------------------------------

# `get_session` is already an async-generator dependency that commits on success
# and rolls back on error. Re-export it directly rather than wrapping it: an
# `async for` wrapper is abandoned mid-iteration when FastAPI closes the outer
# dependency, so the inner generator's code after `yield` — the commit — never
# runs, and every write is silently lost.
session_dep = get_session


def get_token_service(request: Request) -> TokenService:
    """The token service holds the loaded key ring, so it is built once by the
    lifespan rather than per request — parsing two PEM files on every call to
    `/auth/refresh` would be pure waste."""
    service = getattr(request.app.state, "tokens", None)
    if service is None:
        service = TokenService()
        request.app.state.tokens = service
    return service


# --- write repositories (commands only) ------------------------------------


async def user_write_repo(session: AsyncSession = Depends(session_dep)) -> SqlAlchemyUserWriteRepository:
    return SqlAlchemyUserWriteRepository(session)


async def user_activity_write_repo(
    session: AsyncSession = Depends(session_dep),
) -> SqlAlchemyUserActivityWriteRepository:
    return SqlAlchemyUserActivityWriteRepository(session)


async def otp_repo(session: AsyncSession = Depends(session_dep)) -> SqlAlchemyOtpRepository:
    return SqlAlchemyOtpRepository(session)


async def contact_link_challenge_repo(
    session: AsyncSession = Depends(session_dep),
) -> SqlAlchemyContactLinkChallengeRepository:
    return SqlAlchemyContactLinkChallengeRepository(session)


async def refresh_token_repo(
    session: AsyncSession = Depends(session_dep),
) -> SqlAlchemyRefreshTokenRepository:
    return SqlAlchemyRefreshTokenRepository(session)


async def service_client_repo(
    session: AsyncSession = Depends(session_dep),
) -> SqlAlchemyServiceClientRepository:
    return SqlAlchemyServiceClientRepository(session)


# --- read repositories (queries only) --------------------------------------


async def user_read_repo(session: AsyncSession = Depends(session_dep)) -> SqlAlchemyUserReadRepository:
    return SqlAlchemyUserReadRepository(session)


async def capability_read_repo(session: AsyncSession = Depends(session_dep)) -> SqlAlchemyCapabilityReadRepository:
    return SqlAlchemyCapabilityReadRepository(session)


async def get_identity_summary_query(
    session: AsyncSession = Depends(session_dep),
) -> GetIdentitySummary:
    return GetIdentitySummary(
        users=SqlAlchemyUserReadRepository(session),
        reporting_timezone=settings.identity_reporting_timezone,
    )


async def capability_write_repo(session: AsyncSession = Depends(session_dep)) -> SqlAlchemyCapabilityWriteRepository:
    return SqlAlchemyCapabilityWriteRepository(session)


# --- infrastructure services -----------------------------------------------


def profile_cache(redis: Redis = Depends(get_redis)) -> RedisProfileCache:
    return RedisProfileCache(redis)


def event_publisher(redis: Redis = Depends(get_redis)) -> RedisEventPublisher:
    return RedisEventPublisher(redis)


def otp_rate_limiter(redis: Redis = Depends(get_redis)) -> RedisOtpRateLimiter:
    return RedisOtpRateLimiter(redis)


def review_static_otp_rate_limiter(redis: Redis = Depends(get_redis)) -> RedisReviewStaticOtpRateLimiter:
    return RedisReviewStaticOtpRateLimiter(redis)


def otp_sender(request: Request) -> OtpSender:
    return OtpSenderRouter(getattr(request.app.state, "telegram_client", None))


# --- policies (settings -> plain values for use cases) ----------------------
# Built on each call, not at import, so a changed setting is honoured.


def otp_policy() -> OtpPolicy:
    return OtpPolicy(
        rate_limit_seconds=settings.otp_rate_limit_seconds,
        code_lifetime_seconds=settings.otp_code_lifetime_seconds,
        max_attempts=settings.otp_max_attempts,
        provider=settings.otp_provider,
    )


def review_otp_policy() -> ReviewOtpPolicy:
    return ReviewOtpPolicy(
        enabled=settings.review_static_otp_enabled,
        codes=settings.review_static_otp_codes,
        max_attempts=settings.review_static_otp_max_attempts,
        lock_seconds=settings.review_static_otp_lock_seconds,
    )


# --- commands ---------------------------------------------------------------


def register_user_command(
    users: SqlAlchemyUserWriteRepository = Depends(user_write_repo),
) -> RegisterUser:
    return RegisterUser(users=users)


def request_otp_command(
    otps: SqlAlchemyOtpRepository = Depends(otp_repo),
    users: SqlAlchemyUserWriteRepository = Depends(user_write_repo),
    sender: OtpSender = Depends(otp_sender),
    limiter: RedisOtpRateLimiter = Depends(otp_rate_limiter),
) -> RequestOtp:
    return RequestOtp(
        otps=otps,
        users=users,
        sender=sender,
        rate_limiter=limiter,
        otp=otp_policy(),
        review=review_otp_policy(),
    )


def request_contact_link_otp_command(
    challenges: SqlAlchemyContactLinkChallengeRepository = Depends(contact_link_challenge_repo),
    users: SqlAlchemyUserWriteRepository = Depends(user_write_repo),
    sender: OtpSender = Depends(otp_sender),
    limiter: RedisOtpRateLimiter = Depends(otp_rate_limiter),
) -> RequestContactLinkOtp:
    return RequestContactLinkOtp(
        challenges=challenges,
        users=users,
        sender=sender,
        rate_limiter=limiter,
        otp=otp_policy(),
    )


def verify_contact_link_otp_command(
    challenges: SqlAlchemyContactLinkChallengeRepository = Depends(contact_link_challenge_repo),
    users: SqlAlchemyUserWriteRepository = Depends(user_write_repo),
    events: RedisEventPublisher = Depends(event_publisher),
    cache: RedisProfileCache = Depends(profile_cache),
    limiter: RedisOtpRateLimiter = Depends(otp_rate_limiter),
) -> VerifyContactLinkOtp:
    return VerifyContactLinkOtp(
        rate_limiter=limiter,
        challenges=challenges,
        users=users,
        events=events,
        cache=cache,
        otp=otp_policy(),
    )


def verify_otp_command(
    otps: SqlAlchemyOtpRepository = Depends(otp_repo),
    users: SqlAlchemyUserWriteRepository = Depends(user_write_repo),
    refresh_tokens: SqlAlchemyRefreshTokenRepository = Depends(refresh_token_repo),
    tokens: TokenService = Depends(get_token_service),
    events: RedisEventPublisher = Depends(event_publisher),
    cache: RedisProfileCache = Depends(profile_cache),
    activity: SqlAlchemyUserActivityWriteRepository = Depends(user_activity_write_repo),
    review_limiter: RedisReviewStaticOtpRateLimiter = Depends(review_static_otp_rate_limiter),
    limiter: RedisOtpRateLimiter = Depends(otp_rate_limiter),
) -> VerifyOtp:
    return VerifyOtp(
        otps=otps,
        users=users,
        refresh_tokens=refresh_tokens,
        tokens=tokens,
        events=events,
        cache=cache,
        otp=otp_policy(),
        review=review_otp_policy(),
        activity=activity,
        review_limiter=review_limiter,
        rate_limiter=limiter,
    )


def refresh_token_command(
    refresh_tokens: SqlAlchemyRefreshTokenRepository = Depends(refresh_token_repo),
    users: SqlAlchemyUserWriteRepository = Depends(user_write_repo),
    tokens: TokenService = Depends(get_token_service),
    activity: SqlAlchemyUserActivityWriteRepository = Depends(user_activity_write_repo),
) -> RefreshAccessToken:
    return RefreshAccessToken(refresh_tokens=refresh_tokens, users=users, tokens=tokens, activity=activity)


def logout_command(
    refresh_tokens: SqlAlchemyRefreshTokenRepository = Depends(refresh_token_repo),
) -> Logout:
    return Logout(refresh_tokens=refresh_tokens)


def issue_service_token_command(
    clients: SqlAlchemyServiceClientRepository = Depends(service_client_repo),
    tokens: TokenService = Depends(get_token_service),
) -> IssueServiceToken:
    return IssueServiceToken(clients=clients, tokens=tokens, lifetime_seconds=settings.service_token_lifetime_seconds)


def update_profile_command(
    users: SqlAlchemyUserWriteRepository = Depends(user_write_repo),
    events: RedisEventPublisher = Depends(event_publisher),
    cache: RedisProfileCache = Depends(profile_cache),
) -> UpdateProfile:
    return UpdateProfile(users=users, events=events, cache=cache)


def change_role_command(
    users: SqlAlchemyUserWriteRepository = Depends(user_write_repo),
    events: RedisEventPublisher = Depends(event_publisher),
    cache: RedisProfileCache = Depends(profile_cache),
) -> ChangeRole:
    return ChangeRole(users=users, events=events, cache=cache)


def decide_kyc_command(
    users: SqlAlchemyUserWriteRepository = Depends(user_write_repo),
    events: RedisEventPublisher = Depends(event_publisher),
    cache: RedisProfileCache = Depends(profile_cache),
) -> DecideKyc:
    return DecideKyc(users=users, events=events, cache=cache)


def change_status_command(
    users: SqlAlchemyUserWriteRepository = Depends(user_write_repo),
    refresh_tokens: SqlAlchemyRefreshTokenRepository = Depends(refresh_token_repo),
    events: RedisEventPublisher = Depends(event_publisher),
    cache: RedisProfileCache = Depends(profile_cache),
) -> ChangeStatus:
    return ChangeStatus(users=users, refresh_tokens=refresh_tokens, events=events, cache=cache)


def change_review_account_command(
    users: SqlAlchemyUserWriteRepository = Depends(user_write_repo),
    refresh_tokens: SqlAlchemyRefreshTokenRepository = Depends(refresh_token_repo),
    events: RedisEventPublisher = Depends(event_publisher),
    cache: RedisProfileCache = Depends(profile_cache),
) -> ChangeReviewAccount:
    return ChangeReviewAccount(
        users=users,
        refresh_tokens=refresh_tokens,
        events=events,
        cache=cache,
    )


def request_account_deletion_command(
    users: SqlAlchemyUserWriteRepository = Depends(user_write_repo),
    refresh_tokens: SqlAlchemyRefreshTokenRepository = Depends(refresh_token_repo),
    events: RedisEventPublisher = Depends(event_publisher),
    cache: RedisProfileCache = Depends(profile_cache),
) -> RequestAccountDeletion:
    return RequestAccountDeletion(
        users=users,
        refresh_tokens=refresh_tokens,
        events=events,
        cache=cache,
        grace_days=settings.account_deletion_grace_days,
    )


# --- queries ----------------------------------------------------------------


def get_user_by_id_query(
    users: SqlAlchemyUserReadRepository = Depends(user_read_repo),
    cache: RedisProfileCache = Depends(profile_cache),
) -> GetUserById:
    return GetUserById(users=users, cache=cache)


def get_current_profile_query(
    users: SqlAlchemyUserReadRepository = Depends(user_read_repo),
    cache: RedisProfileCache = Depends(profile_cache),
) -> GetCurrentUserProfile:
    return GetCurrentUserProfile(users=users, cache=cache)


def list_users_query(
    users: SqlAlchemyUserReadRepository = Depends(user_read_repo),
) -> ListUsers:
    return ListUsers(users=users)


def get_my_capabilities_query(
    capabilities: SqlAlchemyCapabilityReadRepository = Depends(capability_read_repo),
    users: SqlAlchemyUserReadRepository = Depends(user_read_repo),
) -> GetMyCapabilities:
    return GetMyCapabilities(
        capabilities=capabilities,
        users=users,
        stale_after_seconds=settings.capability_projection_stale_seconds,
    )


def get_comms_user_phone_query(
    users: SqlAlchemyUserReadRepository = Depends(user_read_repo),
) -> GetCommsUserPhone:
    return GetCommsUserPhone(users=users)


def get_support_user_context_query(
    users: SqlAlchemyUserReadRepository = Depends(user_read_repo),
    capabilities: SqlAlchemyCapabilityReadRepository = Depends(capability_read_repo),
) -> GetSupportUserContext:
    return GetSupportUserContext(users=users, capabilities=capabilities)


def request_capability_command(
    capabilities: SqlAlchemyCapabilityWriteRepository = Depends(capability_write_repo),
    events: RedisEventPublisher = Depends(event_publisher),
    users: SqlAlchemyUserReadRepository = Depends(user_read_repo),
) -> RequestCapability:
    return RequestCapability(capabilities=capabilities, events=events, users=users)


def update_capability_projection_command(
    capabilities: SqlAlchemyCapabilityWriteRepository = Depends(capability_write_repo),
    events: RedisEventPublisher = Depends(event_publisher),
    users: SqlAlchemyUserReadRepository = Depends(user_read_repo),
) -> UpdateCapabilityProjection:
    return UpdateCapabilityProjection(capabilities=capabilities, events=events, users=users)


def update_capability_access_command(
    capabilities: SqlAlchemyCapabilityWriteRepository = Depends(capability_write_repo),
    events: RedisEventPublisher = Depends(event_publisher),
    users: SqlAlchemyUserReadRepository = Depends(user_read_repo),
) -> UpdateCapabilityAccess:
    return UpdateCapabilityAccess(capabilities=capabilities, events=events, users=users)


def update_capability_access_by_service_command(
    capabilities: SqlAlchemyCapabilityWriteRepository = Depends(capability_write_repo),
    events: RedisEventPublisher = Depends(event_publisher),
    users: SqlAlchemyUserReadRepository = Depends(user_read_repo),
) -> UpdateCapabilityAccessByService:
    return UpdateCapabilityAccessByService(capabilities=capabilities, events=events, users=users)


def correct_capability_first_enabled_at_command(
    capabilities: SqlAlchemyCapabilityWriteRepository = Depends(capability_write_repo),
    users: SqlAlchemyUserReadRepository = Depends(user_read_repo),
) -> CorrectCapabilityFirstEnabledAt:
    return CorrectCapabilityFirstEnabledAt(capabilities=capabilities, users=users)


def get_jwks_query(tokens: TokenService = Depends(get_token_service)) -> GetJwks:
    return GetJwks(tokens=tokens)
