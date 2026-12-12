"""Internal DiddiComms endpoint: one participant's phone number per call."""

from uuid import UUID

from fastapi import APIRouter, Depends, Response

from identity_app.core.auth_deps import require_comms_phone_reader
from identity_app.core.deps import get_comms_user_phone_query
from identity_app.modules.identity.application.queries import GetCommsUserPhone
from identity_app.modules.identity.presentation.schemas import CommsUserPhoneResponse

router = APIRouter(prefix="/internal/v1/comms", tags=["internal-comms"])


@router.get("/users/{user_id}/phone", response_model=CommsUserPhoneResponse)
async def get_comms_user_phone(
    user_id: UUID,
    response: Response,
    _caller: None = Depends(require_comms_phone_reader),
    query: GetCommsUserPhone = Depends(get_comms_user_phone_query),
) -> dict:
    """Return the number of one user, so DiddiComms can place a call."""
    response.headers["Cache-Control"] = "no-store"
    return await query(user_id)
