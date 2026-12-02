"""Server-Sent Events stream for the live dashboard."""

import asyncio
import json
import queue
import time
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session, sessionmaker

from app.api.campaigns import get_campaign_or_404, get_session_factory
from app.db import get_session
from app.models import Campaign
from app.services.events_bus import EventBus
from app.services.stats import counts_payload

router = APIRouter(prefix="/campaigns", tags=["events"])

POLL_SECONDS = 0.1


def sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"


def _snapshot(factory: sessionmaker[Session], campaign_id: str) -> list[str]:
    with factory() as session:
        campaign = session.get(Campaign, campaign_id)
        payload = counts_payload(session, campaign_id)
        if campaign is None or payload is None:
            return []
        state = {"state": campaign.state, "last_error": campaign.last_error}
    return [sse("campaign_state", state), sse("counts", payload)]


@router.get("/{campaign_id}/events")
async def campaign_events(
    campaign_id: str,
    request: Request,
    session: Session = Depends(get_session),
    factory: sessionmaker[Session] = Depends(get_session_factory),
) -> StreamingResponse:
    get_campaign_or_404(session, campaign_id)
    bus: EventBus = request.app.state.bus
    heartbeat = float(request.app.state.heartbeat_seconds)

    async def stream() -> AsyncIterator[str]:
        # Subscribe BEFORE reading the snapshot so no change can fall between the two.
        # A delta that also appears in the snapshot is harmless: clients apply updates
        # idempotently.
        sub = bus.subscribe(campaign_id)
        try:
            yield "retry: 2000\n\n"
            for chunk in await run_in_threadpool(_snapshot, factory, campaign_id):
                yield chunk
            last_sent = time.monotonic()
            while True:
                if await request.is_disconnected() or sub.overflowed:
                    return  # overflow: end the stream, EventSource reconnects and re-syncs
                sent_any = False
                while True:
                    try:
                        event, data = sub.queue.get_nowait()
                    except queue.Empty:
                        break
                    yield sse(event, data)
                    sent_any = True
                now = time.monotonic()
                if sent_any:
                    last_sent = now
                elif now - last_sent >= heartbeat:
                    yield sse("heartbeat", {"ts": time.time()})
                    last_sent = now
                await asyncio.sleep(POLL_SECONDS)
        finally:
            bus.unsubscribe(sub)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )
