"""The consumer-side port — what Wallet, Fund, Ride, Shop and the rest actually
integrate against.

This module is pure (no technology import): the errors, the identity value and
the port. The JWKS download code (httpx, PyJWT) is in
`shared_kernel/infra/identity_provider.py`. Both are written to be **copied into
a consuming service**, or packaged later as a small shared library.

It implements the rule stated in the contract's §0: verification happens
locally, against a cached JWKS, with no network call to DiddiFreeID on the
request path. The only traffic is a periodic key refresh, plus an immediate one
when a token arrives signed by an unknown `kid` — the signal that a rotation
just happened.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol
from uuid import UUID


class IdentityError(Exception):
    """Base class — a consumer maps these onto its own error envelope."""


class TokenExpired(IdentityError):
    """Consumers answer `401 TOKEN_EXPIRED`; the frontend then calls
    `POST /auth/refresh` itself. A module must never refresh on the user's
    behalf (contract §2)."""


class TokenInvalid(IdentityError):
    """Malformed, wrong signature, or signed by a key we cannot find."""


class UserNotActive(IdentityError):
    """Signature valid, but `status != active` — a suspended account. The
    contract requires refusing the action even though the token verifies."""


@dataclass(frozen=True)
class VerifiedIdentity:
    user_id: UUID
    role: str
    status: str


class IdentityVerifierPort(Protocol):
    """What a module needs from DiddiFreeID on the request path. Deliberately
    one method: anything more would tempt a module into synchronous calls."""

    async def verify(self, access_token: str) -> VerifiedIdentity:
        ...
