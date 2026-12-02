"""In-process pub/sub that carries worker events to SSE clients.

Workers run in plain threads and publish synchronously; each SSE client owns a bounded
thread-safe queue that the async endpoint drains. A client that falls too far behind is
flagged `overflowed`: its stream ends and the browser reconnects to a fresh snapshot,
so a slow client can never block a worker or grow memory without bound.
"""

import logging
import queue
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from app.services.stats import counts_payload

log = logging.getLogger(__name__)

QUEUE_SIZE = 2000


@dataclass(eq=False)  # identity semantics: instances live in a set
class Subscription:
    campaign_id: str
    queue: "queue.Queue[tuple[str, dict[str, Any]]]" = field(
        default_factory=lambda: queue.Queue(maxsize=QUEUE_SIZE)
    )
    overflowed: bool = False


class EventBus:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subs: dict[str, set[Subscription]] = {}

    def subscribe(self, campaign_id: str) -> Subscription:
        sub = Subscription(campaign_id)
        with self._lock:
            self._subs.setdefault(campaign_id, set()).add(sub)
        return sub

    def unsubscribe(self, sub: Subscription) -> None:
        with self._lock:
            subs = self._subs.get(sub.campaign_id)
            if subs is not None:
                subs.discard(sub)
                if not subs:
                    del self._subs[sub.campaign_id]

    def subscriber_count(self, campaign_id: str) -> int:
        with self._lock:
            return len(self._subs.get(campaign_id, ()))

    def publish(self, campaign_id: str, event: str, data: dict[str, Any]) -> None:
        with self._lock:
            targets = list(self._subs.get(campaign_id, ()))
        for sub in targets:
            try:
                sub.queue.put_nowait((event, data))
            except queue.Full:
                sub.overflowed = True


def make_publisher(
    bus: EventBus, session_factory: sessionmaker[Session]
) -> Callable[[str, str, dict], None]:
    """Publisher handed to workers. Every recipient/state change also emits fresh counters,
    so the dashboard counters can never drift from the database."""

    def publish(campaign_id: str, event: str, data: dict) -> None:
        bus.publish(campaign_id, event, data)
        if event in ("recipient", "campaign_state") and bus.subscriber_count(campaign_id):
            try:
                with session_factory() as session:
                    payload = counts_payload(session, campaign_id)
                if payload is not None:
                    bus.publish(campaign_id, "counts", payload)
            except Exception:  # never let a dashboard problem break sending
                log.exception("could not publish counters for %s", campaign_id)

    return publish
