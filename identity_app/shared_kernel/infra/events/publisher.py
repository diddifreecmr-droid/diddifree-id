"""Event publisher — Redis Streams (the only file that builds the Redis message).

The contract (§4) leaves the transport open, to be settled with the Infra team.
It is settled here as **Redis Streams**, not Pub/Sub and not Kafka, for a reason
worth writing down because it will be re-litigated:

  * Pub/Sub was the starting point and does not persist. A subscriber that is
    down when an event fires never learns of it. Tolerable for cache
    invalidation; not tolerable for `user.registered`, which is what makes
    Wallet create an account — a missed one leaves a user with no wallet and
    nothing to notice it by.
  * Streams fix exactly that, on the Redis already deployed. Entries persist,
    consumer groups track per-module progress, and an entry stays pending until
    the module acknowledges it — so a consumer that crashes mid-handling gets
    the event again instead of losing it.
  * Kafka would also fix it, and buys partitioning, long retention and replay
    at arbitrary depth. It also brings a cluster to operate, monitor and keep
    alive. For twelve modules of which most are unwritten, that is a real cost
    against a problem Streams already solves. The day event volume, ordering
    guarantees across partitions, or independent replay of months of history
    matter, this file is what changes — the rest of the service does not know
    which transport is underneath.

**Retention is bounded** (`STREAM_MAX_LEN`). A module offline longer than that
window cannot catch up from the stream and must call `GET /users/backfill`.
That endpoint exists precisely because no broker choice removes the need for it.

Ordering: one stream for every event type, so a user's `role_changed` can never
be delivered after the `suspended` that followed it. Consumers filter by name.
"""

from __future__ import annotations

import json
import logging

from redis.asyncio import Redis

from identity_app.core.logging import get_request_id
from identity_app.core.metrics import observe_event_publish
from identity_app.core.tracing import inject_trace_context
from identity_app.modules.identity.domain.events import DomainEvent
from identity_app.shared_kernel.events.contracts import STREAM_KEY, STREAM_MAX_LEN

logger = logging.getLogger(__name__)


class RedisEventPublisher:
    def __init__(self, redis: Redis, stream: str = STREAM_KEY) -> None:
        self._redis = redis
        self._stream = stream

    async def publish(self, event: DomainEvent) -> None:
        payload = event.to_payload()
        trace_headers = inject_trace_context()
        request_id = get_request_id()
        if request_id:
            trace_headers["request_id"] = request_id
        try:
            await self._redis.xadd(
                self._stream,
                {
                    "event": event.name,
                    "payload": json.dumps(payload),
                    # Keep telemetry metadata out of the domain payload so
                    # existing consumers remain compatible. Consumers that
                    # support tracing can extract these W3C headers.
                    **trace_headers,
                },
                maxlen=STREAM_MAX_LEN,
                approximate=True,
            )
            logger.info("Événement de domaine publié", extra={"event": "domain_event.published"})
            observe_event_publish(event=event.name, result="success")
        except Exception:
            # Never let a bus failure roll back a completed write. The user IS
            # registered; the account exists. Failing the HTTP call here would
            # tell the client the opposite of what the database now holds.
            #
            # This is the residual gap that no transport closes on its own: the
            # write landed and the event did not. `GET /users/backfill` is how a
            # module recovers from it.
            logger.error(
                "publication de l'événement %s impossible",
                event.name,
                exc_info=True,
                extra={"event": "domain_event.publish_failed"},
            )
            observe_event_publish(event=event.name, result="error")
