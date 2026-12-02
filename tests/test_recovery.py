"""Crash recovery: a killed worker must never lead to a duplicate send."""

import contextlib

import pytest

from app.services import mailer
from app.services.sender import INTERRUPTED_MESSAGE, recover_interrupted
from tests.helpers import (
    assert_at_most_once,
    campaign,
    make_campaign,
    new_worker,
    recipient,
    statuses,
)

EMAILS = [f"user{i}@example.com" for i in range(1, 6)]


class HardKill(BaseException):
    """Simulates the process dying: not an Exception, so no handler can clean up."""


def test_killed_worker_leaves_row_sending_then_recovery_marks_unknown(
    session_factory, settings, fake_smtp, monkeypatch
):
    real_send = mailer.MailerSession.send
    calls = {"n": 0}

    def send_then_die(self, msg):
        calls["n"] += 1
        if calls["n"] == 3:  # the process "dies" while sending to the 3rd recipient
            raise HardKill
        return real_send(self, msg)

    monkeypatch.setattr(mailer.MailerSession, "send", send_then_die)
    cid = make_campaign(session_factory, settings, EMAILS)
    w = new_worker(cid, fake_smtp, session_factory, settings)
    with contextlib.suppress(HardKill):
        w.run()

    # state exactly as a killed process would leave it
    st = statuses(session_factory, cid)
    assert st["user3@example.com"] == "sending"
    assert campaign(session_factory, cid).state == "running"
    assert fake_smtp.deliveries("user3@example.com") == 0

    monkeypatch.setattr(mailer.MailerSession, "send", real_send)

    # --- "restart": startup recovery
    assert recover_interrupted(session_factory) == (1, 1)
    st = statuses(session_factory, cid)
    assert st["user3@example.com"] == "unknown"
    assert recipient(session_factory, cid, "user3@example.com").error == INTERRUPTED_MESSAGE
    assert campaign(session_factory, cid).state == "paused"
    assert st["user4@example.com"] == st["user5@example.com"] == "pending"

    # --- user resumes: pending rows continue, the unknown one is NOT sent
    new_worker(cid, fake_smtp, session_factory, settings).run()
    st = statuses(session_factory, cid)
    assert st["user3@example.com"] == "unknown"
    assert [v for k, v in st.items() if k != "user3@example.com"] == ["sent"] * 4
    assert fake_smtp.deliveries("user3@example.com") == 0
    assert campaign(session_factory, cid).state == "done"
    assert_at_most_once(fake_smtp)


def test_recovery_is_idempotent_and_leaves_other_rows_alone(session_factory, settings):
    cid = make_campaign(session_factory, settings, EMAILS[:3], state="done")
    assert recover_interrupted(session_factory) == (0, 0)
    assert set(statuses(session_factory, cid).values()) == {"pending"}
    assert campaign(session_factory, cid).state == "done"


def test_recovery_runs_when_the_app_starts(session_factory, settings, fake_smtp):
    from fastapi.testclient import TestClient

    from app.main import create_app

    cid = make_campaign(session_factory, settings, EMAILS[:2])  # state: running
    with session_factory() as s:
        from app.models import Recipient

        s.query(Recipient).filter_by(campaign_id=cid, email=EMAILS[0]).update({"status": "sending"})
        s.commit()
    with TestClient(create_app(session_factory)):
        pass  # entering the context runs the lifespan startup
    assert recipient(session_factory, cid, EMAILS[0]).status == "unknown"
    assert campaign(session_factory, cid).state == "paused"


@pytest.mark.parametrize("kill_at", [1, 2, 4])
def test_invariant_across_kill_points(session_factory, settings, fake_smtp, monkeypatch, kill_at):
    real_send = mailer.MailerSession.send
    calls = {"n": 0}

    def send_then_die(self, msg):
        calls["n"] += 1
        if calls["n"] == kill_at:
            raise HardKill
        return real_send(self, msg)

    monkeypatch.setattr(mailer.MailerSession, "send", send_then_die)
    cid = make_campaign(session_factory, settings, EMAILS)
    with contextlib.suppress(HardKill):
        new_worker(cid, fake_smtp, session_factory, settings).run()
    monkeypatch.setattr(mailer.MailerSession, "send", real_send)
    recover_interrupted(session_factory)
    new_worker(cid, fake_smtp, session_factory, settings).run()
    recover_interrupted(session_factory)  # a second restart changes nothing
    new_worker(cid, fake_smtp, session_factory, settings).run()
    assert_at_most_once(fake_smtp)
    assert len(fake_smtp.received) == 4  # everyone but the interrupted recipient
