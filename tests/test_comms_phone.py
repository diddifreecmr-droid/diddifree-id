"""`GET /internal/v1/comms/users/{user_id}/phone` (ticket 572)."""

from uuid import uuid4

from identity_app.core.settings import settings
from tests.conftest import API

SCOPE = "identity:comms-phone:read"


def comms_headers(app, *, service: str = "diddicomms", scopes: tuple[str, ...] = (SCOPE,)) -> dict[str, str]:
    client_id = f"{service}-staging-diddifreeid"
    token = app.state.tokens.issue_service_token(
        service_name=service,
        client_id=client_id,
        audience=settings.jwt_issuer,
        scopes=scopes,
        lifetime_seconds=600,
    )
    return {"Authorization": f"Bearer {token}", "X-Client-ID": client_id}


def url(user_id) -> str:  # noqa: ANN001
    return f"/internal/v1/comms/users/{user_id}/phone"


async def test_comms_reads_only_the_phone_of_an_active_user(client, user_session):
    from identity_app.main import app

    user = user_session["user"]

    response = await client.get(url(user["id"]), headers=comms_headers(app))

    assert response.status_code == 200, response.text
    assert response.json() == {"user_id": user["id"], "phone_e164": user["phone"]}
    assert response.headers["Cache-Control"] == "no-store"


async def test_comms_phone_is_null_for_an_unverified_account(client, phone_factory):
    from identity_app.main import app

    registered = await client.post(f"{API}/auth/register", json={"phone": phone_factory()})
    assert registered.status_code == 201, registered.text
    user_id = registered.json()["user_id"]

    response = await client.get(url(user_id), headers=comms_headers(app))

    assert response.status_code == 200, response.text
    assert response.json() == {"user_id": user_id, "phone_e164": None}


async def test_comms_phone_unknown_user_is_404(client):
    from identity_app.main import app

    response = await client.get(url(uuid4()), headers=comms_headers(app))

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "USER_NOT_FOUND"


async def test_comms_phone_rejects_another_service(client, user_session):
    from identity_app.main import app

    response = await client.get(url(user_session["user"]["id"]), headers=comms_headers(app, service="diddisupport"))

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "SERVICE_COMMS_PHONE_FORBIDDEN"


async def test_comms_phone_requires_its_dedicated_scope(client, user_session):
    from identity_app.main import app

    response = await client.get(
        url(user_session["user"]["id"]),
        headers=comms_headers(app, scopes=("identity:support-context:read",)),
    )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "SERVICE_SCOPE_INVALID"


async def test_comms_phone_rejects_a_user_token(client, user_session):
    response = await client.get(
        url(user_session["user"]["id"]),
        headers={**user_session["headers"], "X-Client-ID": "diddicomms-staging-diddifreeid"},
    )

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "SERVICE_TOKEN_INVALID"
