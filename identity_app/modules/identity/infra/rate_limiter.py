"""OTP rate limiting, in Redis (architecture §8).

Two independent counters guard `POST /auth/otp/request`:

  * per identifier — stops one phone number or e-mail address being spammed;
  * per IP — stops one caller enumerating many numbers from a single source.

Redis rather than the database because these keys expire on their own and are
written on every attempt, including the ones that are rejected. Putting that
write volume in PostgreSQL would mean a transaction per rejected request.
"""

from __future__ import annotations

import logging

from redis.asyncio import Redis

logger = logging.getLogger(__name__)

# Per-IP allowance over the same window as the per-phone one. Higher than the
# phone limit on purpose: a shared connection (an office, a mobile carrier NAT)
# legitimately produces several signups in a row.
IP_REQUESTS_PER_WINDOW = 10
IP_WINDOW_SECONDS = 600

# Waits after the 2nd, 3rd, 4th and later codes. The first one is
# `OTP_RATE_LIMIT_SECONDS` (60). Forgotten 24 h after the last send.
LATER_COOLDOWNS_SECONDS = (120, 300, 3600, 86400)
SENDS_WINDOW_SECONDS = 86400


class RedisOtpRateLimiter:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def reserve(self, identifier: str, channel: str, cooldown_seconds: int) -> int:
        """Take the right to send one code, before sending it.

        Returns 0 when the caller may send, else the seconds left to wait. The
        `SET NX` makes it atomic: of two parallel requests, only one sends.
        """
        if cooldown_seconds <= 0:
            return 0
        try:
            failed = await self._redis.ttl(f"identity:otp:failed:{identifier}:{channel}")
            if failed > 0:
                return int(failed)
            key = f"identity:otp:cooldown:{identifier}"
            if await self._redis.set(key, "1", nx=True, ex=cooldown_seconds):
                return 0
            return max(int(await self._redis.ttl(key)), 1)
        except Exception:
            # Fail open. A Redis outage must not make signup impossible; the
            # per-code attempt counter in Postgres still stands.
            logger.warning("cooldown OTP indisponible", exc_info=True)
            return 0

    async def confirm_sent(self, identifier: str, cooldown_seconds: int) -> int:
        """Count one code sent and return the wait before the next one."""
        if cooldown_seconds <= 0:
            return cooldown_seconds
        delays = (cooldown_seconds, *LATER_COOLDOWNS_SECONDS)
        try:
            sends_key = f"identity:otp:sends:{identifier}"
            sends = await self._redis.incr(sends_key)
            delay = delays[min(sends, len(delays)) - 1]
            await self._redis.expire(sends_key, SENDS_WINDOW_SECONDS)
            await self._redis.set(f"identity:otp:cooldown:{identifier}", "1", ex=delay)
            return delay
        except Exception:
            logger.warning("impossible d'armer le cooldown OTP", exc_info=True)
            return cooldown_seconds

    async def release(self, identifier: str) -> None:
        """Give a reservation back: nothing was sent."""
        try:
            await self._redis.delete(f"identity:otp:cooldown:{identifier}")
        except Exception:
            logger.warning("impossible de libérer le cooldown OTP", exc_info=True)

    async def mark_failed(self, identifier: str, channel: str, cooldown_seconds: int) -> None:
        """The provider refused: block this channel only, so another can be tried."""
        await self.release(identifier)
        if cooldown_seconds <= 0:
            return
        try:
            await self._redis.set(f"identity:otp:failed:{identifier}:{channel}", "1", ex=cooldown_seconds)
        except Exception:
            logger.warning("impossible d'armer le cooldown OTP du canal", exc_info=True)

    async def reset(self, identifier: str) -> None:
        """A correct code proves the messages arrive: start again from the first step."""
        try:
            await self._redis.delete(f"identity:otp:sends:{identifier}", f"identity:otp:cooldown:{identifier}")
        except Exception:
            logger.warning("impossible de remettre à zéro le cooldown OTP", exc_info=True)

    async def hit_ip(self, ip: str) -> bool:
        """Count one request from `ip`. Returns False when over the allowance."""
        if not ip:
            return True
        key = f"identity:otp:ip:{ip}"
        try:
            count = await self._redis.incr(key)
            if count == 1:
                await self._redis.expire(key, IP_WINDOW_SECONDS)
            return count <= IP_REQUESTS_PER_WINDOW
        except Exception:
            logger.warning("rate-limit OTP indisponible (ip), passage en fail-open", exc_info=True)
            return True


class RedisReviewStaticOtpRateLimiter:
    """Protect the deliberately long-lived Review code from online guessing.

    Unlike a regular OTP, a Review code does not expire after five minutes.
    The limiter therefore fails closed: if Redis is unavailable, a static code
    cannot be verified rather than becoming a one-million-value password with
    no online defence.
    """

    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    @staticmethod
    def _failures_key(user_id: str) -> str:
        return f"identity:review-static-otp:failures:{user_id}"

    @staticmethod
    def _lock_key(user_id: str) -> str:
        return f"identity:review-static-otp:lock:{user_id}"

    async def lock_seconds_remaining(self, user_id: str) -> int:
        try:
            return max(await self._redis.ttl(self._lock_key(user_id)), 0)
        except Exception as exc:
            logger.error("limiteur Review OTP indisponible", exc_info=True)
            raise RuntimeError("REVIEW_OTP_RATE_LIMIT_UNAVAILABLE") from exc

    async def register_failure(
        self,
        user_id: str,
        *,
        max_attempts: int,
        lock_seconds: int,
    ) -> tuple[int, int]:
        """Return `(attempts, lock_seconds_remaining)` after one failure."""
        try:
            failures_key = self._failures_key(user_id)
            attempts = await self._redis.incr(failures_key)
            if attempts == 1:
                await self._redis.expire(failures_key, lock_seconds)
            if attempts >= max_attempts:
                await self._redis.set(self._lock_key(user_id), "1", ex=lock_seconds)
                await self._redis.delete(failures_key)
                return attempts, lock_seconds
            return attempts, 0
        except Exception as exc:
            logger.error("limiteur Review OTP indisponible", exc_info=True)
            raise RuntimeError("REVIEW_OTP_RATE_LIMIT_UNAVAILABLE") from exc

    async def reset_failures(self, user_id: str) -> None:
        try:
            await self._redis.delete(self._failures_key(user_id))
        except Exception as exc:
            logger.error("limiteur Review OTP indisponible", exc_info=True)
            raise RuntimeError("REVIEW_OTP_RATE_LIMIT_UNAVAILABLE") from exc
