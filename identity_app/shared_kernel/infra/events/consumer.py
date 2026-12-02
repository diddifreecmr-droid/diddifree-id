"""Event consumer helper — Redis Streams. Sample code, meant to be copied by subscribers."""

from __future__ import annotations

import json
import logging

from redis.asyncio import Redis
from redis.exceptions import ResponseError

from identity_app.shared_kernel.events.contracts import STREAM_KEY

logger = logging.getLogger(__name__)


class RedisEventConsumer:
    """Consumer-side helper, meant to be copied into a subscribing module.

    Typical loop in, say, Wallet::

        consumer = RedisEventConsumer(redis, group="diddi-wallet", name="worker-1")
        await consumer.ensure_group(from_beginning=True)

        # After a restart, finish what was delivered but never acknowledged.
        for entry_id, event in await consumer.read_pending():
            await handle(event)
            await consumer.ack(entry_id)

        while True:
            for entry_id, event in await consumer.read():
                await handle(event)
                await consumer.ack(entry_id)

    Acknowledge **after** handling, never before: the gap between the two is
    what turns a crash into a redelivery instead of a lost event. Handlers must
    therefore be idempotent — at-least-once is what this gives you, and exactly
    -once is not on offer from any broker without the handler's cooperation.
    """

    def __init__(
        self,
        redis: Redis,
        *,
        group: str,
        name: str,
        stream: str = STREAM_KEY,
    ) -> None:
        self._redis = redis
        self._stream = stream
        self._group = group
        self._name = name

    async def ensure_group(self, *, from_beginning: bool = True) -> None:
        """Create the consumer group if it does not exist.

        `from_beginning` replays everything still retained — what a module wants
        the first time it subscribes. `False` starts at the tail, for a group
        that only cares about what happens next.
        """
        start_id = "0" if from_beginning else "$"
        try:
            await self._redis.xgroup_create(
                self._stream,
                self._group,
                id=start_id,
                mkstream=True,
            )
            logger.info("groupe de consommateurs %r créé sur %s", self._group, self._stream)
        except ResponseError as exc:
            # Already there — the normal case on every restart after the first.
            if "BUSYGROUP" not in str(exc):
                raise

    async def read(self, *, count: int = 10, block_ms: int = 5000) -> list[tuple[str, dict]]:
        """Fetch entries never delivered to this group."""
        response = await self._redis.xreadgroup(
            self._group,
            self._name,
            {self._stream: ">"},
            count=count,
            block=block_ms,
        )
        return _decode(response)

    async def read_pending(self, *, count: int = 100) -> list[tuple[str, dict]]:
        """Fetch entries delivered to *this consumer* but never acknowledged.

        Call it on startup: these are the events that were in flight when the
        process last died.
        """
        response = await self._redis.xreadgroup(
            self._group,
            self._name,
            {self._stream: "0"},
            count=count,
        )
        return _decode(response)

    async def ack(self, entry_id: str) -> None:
        await self._redis.xack(self._stream, self._group, entry_id)


def _decode(response) -> list[tuple[str, dict]]:  # noqa: ANN001 — redis-py's nested shape
    events: list[tuple[str, dict]] = []
    for _stream, entries in response or []:
        for entry_id, fields in entries:
            try:
                events.append((entry_id, json.loads(fields["payload"])))
            except (KeyError, ValueError):
                # A malformed entry must not stall the consumer on every poll.
                # Log it and move on; it stays in the pending list for a human.
                logger.error("entrée d'événement illisible : %s", entry_id, exc_info=True)
    return events
