"""The phone number DiddiComms needs to place a call, and nothing else."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from identity_app.core.errors import ApiError
from identity_app.modules.identity.domain.entities import SESSION_ALLOWED_STATUSES
from identity_app.modules.identity.domain.interfaces import UserReadRepository


@dataclass
class GetCommsUserPhone:
    """A number is returned only for an account that can hold a session.

    No `phone_verified` flag is stored: an account activated by e-mail keeps
    the number typed at registration, unproven.
    """

    users: UserReadRepository

    async def __call__(self, user_id: UUID) -> dict:
        user = await self.users.get_by_id(user_id)
        if user is None:
            raise ApiError(404, "USER_NOT_FOUND", "Aucun utilisateur trouvé avec cet identifiant.")

        phone = user.phone if user.status in SESSION_ALLOWED_STATUSES else None
        return {"user_id": str(user.id), "phone_e164": phone}
