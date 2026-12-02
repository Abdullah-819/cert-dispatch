"""SSE tests run against a real uvicorn server: ASGI test clients buffer whole responses,
so they cannot observe a live event stream."""

import json
import threading
import time

import httpx
import pytest
import uvicorn

from app.config import get_settings
from app.db import get_session
from app.main import create_app
from app.services.events_bus import EventBus
from tests.fake_smtp import free_port
from tests.helpers import make_campaign, smtp_for, wait_for

EMAILS = [f"e{i}@example.com" for i in range(1, 6)]


@pytest.fixture
def live(settings, session_factory):
    app = create_app(session_factory)

    def _session():
        with session_factory() as s:
            yield s

    app.dependency_overrides[get_session] = _session
    app.dependency_overrides[get_settings] = lambda: settings
    app.state.heartbeat_seconds = 0.4
    port = free_port()
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    assert wait_for(lambda: server.started, 10)
    yield f"http://127.0.0.1:{port}", app
    app.state.registry.shutdown(5)
    server.should_exit = True
    thread.join(10)


class Stream:
    """Collects SSE events from a background reader thread."""

    def __init__(self, url):
        self.events: list[tuple[str, dict]] = []
        self.closed = threading.Event()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._read, args=(url,), daemon=True)
        self._thread.start()

    def _read(self, url):
        try:
            with httpx.stream("GET", url, timeout=httpx.Timeout(10, read=None)) as r:
                self.status = r.status_code
                self.content_type = r.headers.get("content-type", "")
                event = None
                for line in r.iter_lines():
                    if self._stop.is_set():
                        break
                    if line.startswith("event: "):
                        event = line[7:]
                    elif line.startswith("data: ") and event:
                        self.events.append((event, json.loads(line[6:])))
                        event = None
        except httpx.HTTPError:
            pass
        finally:
            self.closed.set()

    def names(self):
        return [e for e, _ in self.events]

    def of(self, name):
        return [d for e, d in self.events if e == name]

    def wait(self, predicate, timeout=15):
        return wait_for(lambda: predicate(self), timeout)

    def close(self):
        self._stop.set()


def start_campaign(base, cid, fake_smtp, delay=0):
    body = {
        "host": fake_smtp.host,
        "port": fake_smtp.port,
        "security": "none",
        "username": "user",
        "password": "s3cret-pass",
        "from_address": "certs@example.org",
        "delay_seconds": delay,
    }
    r = httpx.post(f"{base}/api/campaigns/{cid}/start", json=body, timeout=10)
    assert r.status_code == 200, r.text


def test_snapshot_first_then_deltas(live, settings, session_factory, fake_smtp):
    base, _ = live
    cid = make_campaign(session_factory, settings, EMAILS, state="draft")
    s = Stream(f"{base}/api/campaigns/{cid}/events")
    assert s.wait(lambda s: len(s.events) >= 2)
    assert s.status == 200 and s.content_type.startswith("text/event-stream")

    # snapshot = campaign_state then counts, before anything has been sent
    assert s.names()[:2] == ["campaign_state", "counts"]
    assert s.of("campaign_state")[0]["state"] == "draft"
    snap = s.of("counts")[0]
    assert snap["total"] == 5 and snap["pending"] == 5 and snap["sent"] == 0
    assert snap["progress"] == 0 and snap["state"] == "draft"

    start_campaign(base, cid, fake_smtp)
    assert s.wait(lambda s: any(d["state"] == "done" for d in s.of("campaign_state")))
    assert s.wait(lambda s: s.of("counts")[-1]["sent"] == 5)
    s.close()

    # a `recipient` delta for EVERY status change: sending then sent for each recipient
    per_recipient: dict[str, list[str]] = {}
    for d in s.of("recipient"):
        per_recipient.setdefault(d["email"], []).append(d["status"])
    assert set(per_recipient) == set(EMAILS)
    for email, seq in per_recipient.items():
        assert seq == ["sending", "sent"], (email, seq)
    assert {"id", "email", "name", "status", "error", "updated_at"} <= set(s.of("recipient")[0])

    final = s.of("counts")[-1]
    assert final["sent"] == 5 and final["pending"] == 0 and final["progress"] == 100
    assert final["state"] == "done"
    assert s.of("campaign_state")[-1]["state"] == "done"


def test_counts_progress_moves_monotonically(live, settings, session_factory, fake_smtp):
    base, _ = live
    cid = make_campaign(session_factory, settings, EMAILS, state="draft")
    s = Stream(f"{base}/api/campaigns/{cid}/events")
    assert s.wait(lambda s: len(s.events) >= 2)
    start_campaign(base, cid, fake_smtp)
    assert s.wait(lambda s: s.of("counts")[-1]["progress"] == 100)
    s.close()
    progress = [c["progress"] for c in s.of("counts")]
    assert progress == sorted(progress)
    for c in s.of("counts"):
        assert c["total"] == 5
        assert (
            c["pending"] + c["sending"] + c["sent"] + c["failed"] + c["invalid"] + c["unknown"] == 5
        )


def test_failures_and_unknown_are_streamed_with_reasons(live, settings, session_factory, fake_smtp):
    base, _ = live
    fake_smtp.reject_rcpt = {"e2@example.com"}
    fake_smtp.drop_on = {"e4@example.com"}
    cid = make_campaign(session_factory, settings, EMAILS, state="draft")
    s = Stream(f"{base}/api/campaigns/{cid}/events")
    assert s.wait(lambda s: len(s.events) >= 2)
    start_campaign(base, cid, fake_smtp)
    assert s.wait(lambda s: any(d["state"] == "done" for d in s.of("campaign_state")))
    s.close()
    last = {}
    for d in s.of("recipient"):
        last[d["email"]] = d
    assert last["e2@example.com"]["status"] == "failed"
    assert "Mailbox unavailable" in last["e2@example.com"]["error"]
    assert last["e4@example.com"]["status"] == "unknown"
    assert "verify manually" in last["e4@example.com"]["error"]
    final = s.of("counts")[-1]
    assert (final["sent"], final["failed"], final["unknown"]) == (3, 1, 1)


def test_fatal_stop_is_streamed_with_reason(live, settings, session_factory, fake_smtp):
    base, _ = live
    fake_smtp.reject_login = True
    cid = make_campaign(session_factory, settings, EMAILS, state="draft")
    s = Stream(f"{base}/api/campaigns/{cid}/events")
    assert s.wait(lambda s: len(s.events) >= 2)
    start_campaign(base, cid, fake_smtp)
    assert s.wait(lambda s: any(d["state"] == "stopped_error" for d in s.of("campaign_state")))
    s.close()
    stop = [d for d in s.of("campaign_state") if d["state"] == "stopped_error"][0]
    assert "authentication failed" in stop["last_error"]
    assert "s3cret-pass" not in json.dumps(s.events)


def test_new_client_after_the_fact_gets_full_current_snapshot(
    live, settings, session_factory, fake_smtp
):
    """This is what EventSource's auto-reconnect relies on to re-sync."""
    base, _ = live
    cid = make_campaign(session_factory, settings, EMAILS, state="draft")
    start_campaign(base, cid, fake_smtp)
    assert wait_for(lambda: len(fake_smtp.received) == 5)
    assert wait_for(lambda: httpx.get(f"{base}/api/campaigns/{cid}").json()["state"] == "done", 10)
    s = Stream(f"{base}/api/campaigns/{cid}/events")
    assert s.wait(lambda s: len(s.events) >= 2)
    s.close()
    assert s.names()[:2] == ["campaign_state", "counts"]
    assert s.of("campaign_state")[0]["state"] == "done"
    assert s.of("counts")[0]["sent"] == 5 and s.of("counts")[0]["progress"] == 100


def test_heartbeat_when_idle(live, settings, session_factory):
    base, _ = live
    cid = make_campaign(session_factory, settings, EMAILS, state="draft")
    s = Stream(f"{base}/api/campaigns/{cid}/events")
    assert s.wait(lambda s: len(s.of("heartbeat")) >= 2, timeout=10)
    s.close()
    assert "ts" in s.of("heartbeat")[0]


def test_events_do_not_leak_between_campaigns(live, settings, session_factory, fake_smtp):
    base, _ = live
    a = make_campaign(
        session_factory, settings, ["a1@example.com", "a2@example.com"], state="draft"
    )
    b = make_campaign(session_factory, settings, ["b1@example.com"], state="draft")
    sa = Stream(f"{base}/api/campaigns/{a}/events")
    assert sa.wait(lambda s: len(s.events) >= 2)
    start_campaign(base, b, fake_smtp)
    assert wait_for(lambda: len(fake_smtp.received) == 1)
    time.sleep(0.5)
    sa.close()
    assert sa.of("recipient") == []
    assert all(c["total"] == 2 and c["sent"] == 0 for c in sa.of("counts"))


def test_unknown_campaign_is_404(live):
    base, _ = live
    assert httpx.get(f"{base}/api/campaigns/nope/events", timeout=5).status_code == 404


def test_disconnect_unsubscribes(live, settings, session_factory):
    base, app = live
    cid = make_campaign(session_factory, settings, EMAILS, state="draft")
    s = Stream(f"{base}/api/campaigns/{cid}/events")
    assert s.wait(lambda s: len(s.events) >= 2)
    assert app.state.bus.subscriber_count(cid) == 1
    s.close()  # reader stops at the next heartbeat and drops the connection
    assert s.closed.wait(10)
    assert wait_for(lambda: app.state.bus.subscriber_count(cid) == 0, 10)


# ----------------------------------------------------------------- event bus unit tests


def test_bus_isolates_campaigns_and_unsubscribes():
    bus = EventBus()
    a, b = bus.subscribe("A"), bus.subscribe("B")
    bus.publish("A", "recipient", {"x": 1})
    assert a.queue.get_nowait() == ("recipient", {"x": 1}) and b.queue.empty()
    bus.unsubscribe(a)
    assert bus.subscriber_count("A") == 0 and bus.subscriber_count("B") == 1


def test_slow_subscriber_is_flagged_not_blocking():
    from app.services import events_bus

    bus = EventBus()
    sub = bus.subscribe("A")
    for i in range(events_bus.QUEUE_SIZE + 5):
        bus.publish("A", "recipient", {"i": i})  # never blocks
    assert sub.overflowed


def test_publisher_adds_counts_to_every_change(session_factory, settings, fake_smtp):
    from app.services.events_bus import make_publisher
    from app.services.sender import CampaignWorker

    bus = EventBus()
    cid = make_campaign(session_factory, settings, EMAILS[:2], state="draft")
    sub = bus.subscribe(cid)
    CampaignWorker(
        cid,
        smtp_for(fake_smtp),
        session_factory,
        settings,
        publish=make_publisher(bus, session_factory),
    ).run()
    names = []
    while not sub.queue.empty():
        names.append(sub.queue.get_nowait()[0])
    assert names.count("recipient") == 4  # sending + sent, twice
    assert names.count("counts") == names.count("recipient") + names.count("campaign_state")
