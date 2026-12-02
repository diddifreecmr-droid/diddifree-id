"""Event contracts — pure: names of the stream, retention, and the publisher interface.

Event names and payload shapes are defined by the domain events in
`modules/identity/domain/events`. This file holds what the publisher and any
consumer must agree on, with no technology import (standard section 9, rule 15).
The Redis code lives in `shared_kernel/infra/events/`.
"""

from __future__ import annotations

from identity_app.modules.identity.domain.events import DomainEvent
from identity_app.modules.identity.domain.interfaces import EventPublisher

#: Single stream, single ordering. Consumers read everything and skip what they
#: do not care about — cheaper than reasoning about cross-stream ordering.
STREAM_KEY = "identity.events"

#: Approximate cap on retained entries. At DiddiFree's expected write rate
#: (registrations, role decisions, suspensions — not per-transaction traffic)
#: this is comfortably weeks of history, which is the window a module has to
#: come back before it needs the backfill route instead.
STREAM_MAX_LEN = 100_000


class NullEventPublisher:
    """No-op publisher, for tests that do not care about the bus."""

    async def publish(self, event: DomainEvent) -> None:  # noqa: ARG002
        return None


__all__ = ["STREAM_KEY", "STREAM_MAX_LEN", "EventPublisher", "NullEventPublisher"]
