"""Outgoing HTTP: one client factory that always carries the correlation id.

Standard section 10, piece P4. Every client of another DIDDI module or of an
outside provider is built here, so `X-Request-ID` leaves with every call, even
when tracing is off (human decision D9: send it everywhere for now). `traceparent`
is added by the httpx instrumentation when tracing is on.

To restrict the id to DIDDI hosts later, add the allow-list in `_should_send`;
nothing else needs to change.
"""

from __future__ import annotations

from typing import Any

import httpx

from identity_app.core.logging import get_request_id, new_request_id

REQUEST_ID_HEADER = "X-Request-ID"


def _should_send(request: httpx.Request) -> bool:  # noqa: ARG001
    """Single place for a future allow-list of internal hosts (decision D9)."""
    return True


async def add_correlation_headers(request: httpx.Request) -> None:
    """httpx request hook: add `X-Request-ID`, the caller's id or a fresh one."""
    if REQUEST_ID_HEADER in request.headers or not _should_send(request):
        return
    request.headers[REQUEST_ID_HEADER] = get_request_id() or new_request_id()


def correlated_async_client(**kwargs: Any) -> httpx.AsyncClient:
    """`httpx.AsyncClient` whose every request carries `X-Request-ID`."""
    hooks = kwargs.pop("event_hooks", None) or {}
    request_hooks = [add_correlation_headers, *hooks.get("request", [])]
    return httpx.AsyncClient(**kwargs, event_hooks={**hooks, "request": request_hooks})
