"""JWKS identity verifier — downloads the public keys (httpx) and checks tokens (PyJWT).

Implements `IdentityVerifierPort` from `shared_kernel/contracts/identity_provider.py`.
Written to be copied into a consuming service (see INTEGRATIONS.md).
"""

from __future__ import annotations

import logging
import time
from uuid import UUID

import httpx
import jwt
from jwt import PyJWK

from identity_app.core.http_client import correlated_async_client
from identity_app.shared_kernel.contracts.identity_provider import (
    TokenExpired,
    TokenInvalid,
    UserNotActive,
    VerifiedIdentity,
)

logger = logging.getLogger(__name__)

ALGORITHM = "RS256"
DEFAULT_JWKS_TTL_SECONDS = 3600


class JwksIdentityVerifier:
    """Local verifier with a cached JWKS.

    Usage in a consuming service (one instance, shared, on app state)::

        verifier = JwksIdentityVerifier("https://api-dev.diddifree.app/identity/v1")
        identity = await verifier.verify(bearer_token)
    """

    def __init__(
        self,
        base_url: str,
        *,
        issuer: str = "diddifree-id",
        ttl_seconds: int = DEFAULT_JWKS_TTL_SECONDS,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._jwks_url = f"{base_url.rstrip('/')}/.well-known/jwks.json"
        self._issuer = issuer
        self._ttl = ttl_seconds
        self._client = client or correlated_async_client(timeout=5.0)
        self._keys: dict[str, PyJWK] = {}
        self._fetched_at: float = 0.0

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _refresh(self) -> None:
        response = await self._client.get(self._jwks_url)
        response.raise_for_status()
        document = response.json()
        self._keys = {jwk["kid"]: PyJWK.from_dict(jwk) for jwk in document.get("keys", [])}
        self._fetched_at = time.monotonic()
        logger.info("JWKS rafraîchi : %s clé(s) — %s", len(self._keys), ", ".join(self._keys))

    async def _key_for(self, kid: str) -> PyJWK:
        stale = (time.monotonic() - self._fetched_at) > self._ttl
        if not self._keys or stale:
            await self._refresh()
        if kid not in self._keys:
            # Unknown kid on a fresh-enough cache means a rotation happened
            # between refreshes. One extra fetch here is what keeps a rotation
            # from logging the whole ecosystem out.
            logger.info("kid inconnu (%s), rafraîchissement immédiat du JWKS", kid)
            await self._refresh()
        try:
            return self._keys[kid]
        except KeyError as exc:
            raise TokenInvalid(f"Aucune clé publique ne correspond au kid {kid!r}.") from exc

    async def verify(self, access_token: str) -> VerifiedIdentity:
        try:
            header = jwt.get_unverified_header(access_token)
        except jwt.InvalidTokenError as exc:
            raise TokenInvalid(str(exc)) from exc

        kid = header.get("kid")
        if not kid:
            raise TokenInvalid("En-tête JWT sans `kid`.")

        key = await self._key_for(kid)

        try:
            claims = jwt.decode(
                access_token,
                key,
                algorithms=[ALGORITHM],
                issuer=self._issuer,
                options={"require": ["exp", "iat", "sub", "role"]},
            )
        except jwt.ExpiredSignatureError as exc:
            raise TokenExpired(str(exc)) from exc
        except jwt.InvalidTokenError as exc:
            raise TokenInvalid(str(exc)) from exc

        status = claims.get("status", "active")
        if status != "active":
            raise UserNotActive(f"Compte en statut {status!r}.")

        try:
            user_id = UUID(claims["sub"])
        except (KeyError, ValueError) as exc:
            raise TokenInvalid("Claim `sub` absent ou malformé.") from exc

        return VerifiedIdentity(user_id=user_id, role=claims["role"], status=status)
