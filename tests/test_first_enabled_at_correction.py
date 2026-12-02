"""Audited admin correction of `first_enabled_at` (ticket 083, point 3)."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select

from tests.conftest import API
from tests.test_capabilities_api import backoffice_headers, service_headers

ACCESS_SCOPE = ("capabilities:access:write",)


def _correction_url(user_id: str) -> str:
    return f"{API}/admin/users/{user_id}/capabilities/diddigo/driver/first-enabled-at-correction"


async def _enable_as_service(client, user_id: str, event_id: str):
    from identity_app.main import app

    return await client.patch(
        f"{API}/pro/internal/users/{user_id}/capabilities/diddigo/driver/access",
        headers=service_headers(app, service="diddigo", scopes=ACCESS_SCOPE),
        json={"access_status": "enabled", "reason": "enabled by hand", "event_id": event_id},
    )


async def _history(user_id: str) -> list[tuple[str | None, str, str, str]]:
    from identity_app.core.database import async_session_factory
    from identity_app.modules.identity.infra import models as orm

    model = orm.UserCapabilityAccessHistoryModel
    async with async_session_factory() as session:
        rows = await session.execute(
            select(model.from_status, model.to_status, model.reason, model.event_id).where(
                model.user_id == UUID(user_id)
            )
        )
        return [tuple(row) for row in rows.all()]


async def test_admin_corrects_first_enabled_at_and_leaves_an_audit_row(client, admin_session, user_session):
    user_id = user_session["user"]["id"]
    enabled = await _enable_as_service(client, user_id, "hand-1")
    assert enabled.status_code == 200, enabled.text
    wrong_date = enabled.json()["first_enabled_at"]

    body = {"first_enabled_at": "2026-03-02T08:00:00Z", "reason": "real approval date", "event_id": "fix-1"}
    fixed = await client.post(_correction_url(user_id), headers=admin_session["headers"], json=body)
    assert fixed.status_code == 200, fixed.text
    assert fixed.json()["first_enabled_at"] == "2026-03-02T08:00:00Z"
    assert fixed.json()["access_status"] == "enabled"

    replay = await client.post(
        _correction_url(user_id),
        headers=admin_session["headers"],
        json=body | {"first_enabled_at": "2026-04-01T00:00:00Z"},
    )
    assert replay.status_code == 200, replay.text
    assert replay.json()["first_enabled_at"] == "2026-03-02T08:00:00Z"

    rows = [row for row in await _history(user_id) if row[3] == "fix-1"]
    assert len(rows) == 1
    from_status, to_status, reason, _event_id = rows[0]
    assert from_status == to_status == "enabled"
    assert wrong_date[:19] in reason
    assert "2026-03-02T08:00:00+00:00" in reason
    assert "admin:" in reason
    assert "real approval date" in reason


async def test_a_service_still_cannot_move_an_existing_first_enabled_at(client, user_session):
    user_id = user_session["user"]["id"]
    first = await _enable_as_service(client, user_id, "hand-2")
    assert first.status_code == 200, first.text
    original = first.json()["first_enabled_at"]

    from identity_app.main import app

    again = await client.patch(
        f"{API}/pro/internal/users/{user_id}/capabilities/diddigo/driver/access",
        headers=service_headers(app, service="diddigo", scopes=ACCESS_SCOPE),
        json={
            "access_status": "enabled",
            "reason": "backfill",
            "event_id": "hand-3",
            "enabled_at": "2026-01-01T00:00:00Z",
        },
    )
    assert again.status_code == 200, again.text
    assert again.json()["first_enabled_at"] == original


async def test_correction_refuses_unknown_never_enabled_and_future(client, admin_session, user_session):
    user_id = user_session["user"]["id"]
    body = {"first_enabled_at": "2026-03-02T08:00:00Z", "reason": "x", "event_id": "fix-a"}

    missing = await client.post(_correction_url(user_id), headers=admin_session["headers"], json=body)
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "CAPABILITY_NOT_FOUND"

    requested = await client.post(f"{API}/pro/capabilities/diddigo/driver/request", headers=user_session["headers"])
    assert requested.status_code == 201
    never = await client.post(
        _correction_url(user_id), headers=admin_session["headers"], json=body | {"event_id": "fix-b"}
    )
    assert never.status_code == 409
    assert never.json()["error"]["code"] == "CAPABILITY_NEVER_ENABLED"

    assert (await _enable_as_service(client, user_id, "hand-4")).status_code == 200
    future = await client.post(
        _correction_url(user_id),
        headers=admin_session["headers"],
        json=body | {"event_id": "fix-c", "first_enabled_at": "2099-01-01T00:00:00Z"},
    )
    assert future.status_code == 422
    assert future.json()["error"]["code"] == "INVALID_ENABLED_AT"
    assert [row for row in await _history(user_id) if row[3] in {"fix-a", "fix-b", "fix-c"}] == []


async def test_only_admin_or_backoffice_can_correct(client, user_session):
    from identity_app.main import app

    user_id = user_session["user"]["id"]
    assert (await _enable_as_service(client, user_id, "hand-5")).status_code == 200
    body = {"first_enabled_at": "2026-03-02T08:00:00Z", "reason": "x", "event_id": "fix-d"}

    by_owner_service = await client.post(
        _correction_url(user_id),
        headers=service_headers(app, service="diddigo", scopes=ACCESS_SCOPE),
        json=body,
    )
    assert by_owner_service.status_code == 403
    by_user = await client.post(_correction_url(user_id), headers=user_session["headers"], json=body)
    assert by_user.status_code in (401, 403)

    by_backoffice = await client.post(
        _correction_url(user_id),
        headers=backoffice_headers(app, scopes=ACCESS_SCOPE),
        json=body | {"event_id": "fix-e"},
    )
    assert by_backoffice.status_code == 200, by_backoffice.text
    assert by_backoffice.json()["first_enabled_at"] == "2026-03-02T08:00:00Z"
    reasons = [row[2] for row in await _history(user_id) if row[3] == "fix-e"]
    assert len(reasons) == 1 and "service:backoffice" in reasons[0]
