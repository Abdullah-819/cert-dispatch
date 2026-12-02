import threading

import pytest

from app.models import Recipient
from tests.helpers import (
    assert_at_most_once,
    assert_correct_attachments,
    campaign,
    make_campaign,
    new_worker,
    recipient,
    statuses,
    wait_for,
)

EMAILS = [f"user{i}@example.com" for i in range(1, 6)]


@pytest.fixture
def run(session_factory, settings, fake_smtp):
    """Run a worker to completion in the calling thread and return its campaign id."""

    def _run(emails=EMAILS, **smtp_over):
        cid = make_campaign(session_factory, settings, emails)
        new_worker(cid, fake_smtp, session_factory, settings, **smtp_over).run()
        return cid

    return _run


def test_all_success(run, fake_smtp, session_factory):
    cid = run()
    assert set(statuses(session_factory, cid).values()) == {"sent"}
    assert len(fake_smtp.received) == 5
    assert_at_most_once(fake_smtp)
    assert_correct_attachments(fake_smtp)
    c = campaign(session_factory, cid)
    assert c.state == "done" and c.finished_at and c.last_error is None
    r = recipient(session_factory, cid, EMAILS[0])
    assert r.attempts == 1 and r.sent_at and r.message_id and r.smtp_code == 250


def test_mix_of_success_550_and_451_then_success(session_factory, settings, fake_smtp):
    fake_smtp.reject_rcpt = {"user2@example.com"}
    fake_smtp.fail_first_n = 2  # each recipient is greylisted twice, then accepted
    cid = make_campaign(session_factory, settings, EMAILS)
    new_worker(cid, fake_smtp, session_factory, settings).run()

    st = statuses(session_factory, cid)
    assert st.pop("user2@example.com") == "failed"
    assert set(st.values()) == {"sent"}
    bad = recipient(session_factory, cid, "user2@example.com")
    assert bad.smtp_code == 550 and "Mailbox unavailable" in bad.error
    assert fake_smtp.deliveries("user2@example.com") == 0
    assert recipient(session_factory, cid, "user1@example.com").attempts == 3  # 2 retries
    assert_at_most_once(fake_smtp)
    assert_correct_attachments(fake_smtp)
    assert campaign(session_factory, cid).state == "done"


def test_transient_errors_exhaust_retries(session_factory, settings, fake_smtp):
    fake_smtp.fail_first_n = 999
    settings.max_retries = 2
    cid = make_campaign(session_factory, settings, EMAILS[:2])
    new_worker(cid, fake_smtp, session_factory, settings).run()
    r = recipient(session_factory, cid, EMAILS[0])
    assert r.status == "failed"
    assert "temporary error, retries exhausted" in r.error
    assert r.attempts == 3  # first try + 2 retries
    assert fake_smtp.received == []
    assert campaign(session_factory, cid).state == "done"


def test_connection_drop_mid_data_is_unknown_and_never_resent(session_factory, settings, fake_smtp):
    fake_smtp.drop_on = {"user3@example.com"}
    cid = make_campaign(session_factory, settings, EMAILS)
    new_worker(cid, fake_smtp, session_factory, settings).run()

    st = statuses(session_factory, cid)
    assert st["user3@example.com"] == "unknown"
    assert [v for k, v in st.items() if k != "user3@example.com"] == ["sent"] * 4
    r = recipient(session_factory, cid, "user3@example.com")
    assert r.attempts == 1 and "verify manually" in r.error
    assert fake_smtp.deliveries("user3@example.com") == 1  # server got it once; we never retried
    assert_at_most_once(fake_smtp)
    assert campaign(session_factory, cid).state == "done"  # later recipients still went out


def test_auth_failure_stops_campaign_and_keeps_recipient_pending(
    session_factory, settings, fake_smtp
):
    fake_smtp.reject_login = True
    cid = make_campaign(session_factory, settings, EMAILS)
    new_worker(cid, fake_smtp, session_factory, settings).run()
    c = campaign(session_factory, cid)
    assert c.state == "stopped_error"
    assert "authentication failed" in c.last_error and "535" in c.last_error
    assert set(statuses(session_factory, cid).values()) == {"pending"}
    assert fake_smtp.received == []


def test_password_never_appears_in_stored_errors(session_factory, settings, fake_smtp):
    from tests.fake_smtp import PASSWORD

    fake_smtp.reject_login = True
    cid = make_campaign(session_factory, settings, EMAILS[:1])
    new_worker(cid, fake_smtp, session_factory, settings).run()
    assert PASSWORD not in (campaign(session_factory, cid).last_error or "")


def test_sender_refused_mid_run_is_fatal_and_rolls_row_back_to_pending(
    session_factory, settings, fake_smtp
):
    fake_smtp.reject_sender = True
    cid = make_campaign(session_factory, settings, EMAILS)
    new_worker(cid, fake_smtp, session_factory, settings).run()
    c = campaign(session_factory, cid)
    assert c.state == "stopped_error" and "sender refused" in c.last_error
    assert set(statuses(session_factory, cid).values()) == {"pending"}
    assert recipient(session_factory, cid, EMAILS[0]).attempts == 0


def test_unreachable_server_stops_campaign_without_touching_recipients(
    session_factory, settings, fake_smtp
):
    settings.max_retries = 1
    cid = make_campaign(session_factory, settings, EMAILS[:2])
    w = new_worker(cid, fake_smtp, session_factory, settings, port=1)
    w.run()
    c = campaign(session_factory, cid)
    assert c.state == "stopped_error" and "could not connect" in c.last_error
    assert set(statuses(session_factory, cid).values()) == {"pending"}


def test_missing_certificate_file_fails_only_that_recipient(session_factory, settings, fake_smtp):
    import os
    from pathlib import Path

    cid = make_campaign(session_factory, settings, EMAILS[:3])
    os.remove(Path(settings.upload_dir) / cid / "user2.pdf")
    new_worker(cid, fake_smtp, session_factory, settings).run()
    st = statuses(session_factory, cid)
    assert st["user2@example.com"] == "failed"
    assert st["user1@example.com"] == st["user3@example.com"] == "sent"
    assert (
        "certificate file is missing" in recipient(session_factory, cid, "user2@example.com").error
    )


def test_unexpected_exception_fails_recipient_and_continues(
    session_factory, settings, fake_smtp, monkeypatch
):
    from app.services import sender

    real = sender.build_message
    calls = {"n": 0}

    def flaky(**kw):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("boom")
        return real(**kw)

    monkeypatch.setattr(sender, "build_message", flaky)
    cid = make_campaign(session_factory, settings, EMAILS[:3])
    new_worker(cid, fake_smtp, session_factory, settings).run()
    st = statuses(session_factory, cid)
    assert list(st.values()).count("sent") == 2
    failed = recipient(session_factory, cid, "user2@example.com")
    assert failed.status == "failed" and "RuntimeError: boom" in failed.error


def test_pause_and_resume_complete_without_duplicates(session_factory, settings, fake_smtp):
    emails = [f"p{i}@example.com" for i in range(8)]
    cid = make_campaign(session_factory, settings, emails, delay=0.15)
    w1 = new_worker(cid, fake_smtp, session_factory, settings)
    w1.start()
    assert wait_for(lambda: len(fake_smtp.received) >= 2)
    w1.request_pause()
    w1.join(10)
    assert not w1.is_alive()

    st = list(statuses(session_factory, cid).values())
    assert campaign(session_factory, cid).state == "paused"
    assert "sent" in st and "pending" in st and "sending" not in st
    sent_at_pause = len(fake_smtp.received)

    w2 = new_worker(cid, fake_smtp, session_factory, settings)
    w2.start()
    w2.join(20)
    assert campaign(session_factory, cid).state == "done"
    assert set(statuses(session_factory, cid).values()) == {"sent"}
    assert len(fake_smtp.received) == 8 > sent_at_pause
    assert_at_most_once(fake_smtp)


def test_pause_finishes_the_current_send_first(session_factory, settings, fake_smtp):
    cid = make_campaign(session_factory, settings, EMAILS, delay=5)
    w = new_worker(cid, fake_smtp, session_factory, settings)
    w.start()
    assert wait_for(lambda: len(fake_smtp.received) == 1)
    w.request_pause()  # worker is in its 5 s delay: pause must interrupt it promptly
    w.join(3)
    assert not w.is_alive()
    assert campaign(session_factory, cid).state == "paused"
    assert len(fake_smtp.received) == 1


def test_only_pending_rows_are_sent_on_resume(session_factory, settings, fake_smtp):
    cid = make_campaign(session_factory, settings, EMAILS[:3], state="paused")
    with session_factory() as s:
        for r in s.query(Recipient).filter_by(campaign_id=cid):
            if r.email == "user1@example.com":
                r.status = "sent"
            if r.email == "user2@example.com":
                r.status = "unknown"
        s.commit()
    new_worker(cid, fake_smtp, session_factory, settings).run()
    assert [r.to for r in fake_smtp.received] == ["user3@example.com"]


def test_worker_discards_credentials(session_factory, settings, fake_smtp):
    cid = make_campaign(session_factory, settings, EMAILS[:1])
    w = new_worker(cid, fake_smtp, session_factory, settings)
    w.run()
    assert w._smtp is None and w._mailer is None


def test_concurrent_claims_never_double_send(session_factory, settings, fake_smtp):
    """Even if two workers were (wrongly) started, a row can be claimed only once."""
    emails = [f"c{i}@example.com" for i in range(10)]
    cid = make_campaign(session_factory, settings, emails)
    workers = [new_worker(cid, fake_smtp, session_factory, settings) for _ in range(2)]
    threads = [threading.Thread(target=w.run) for w in workers]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert_at_most_once(fake_smtp)
    assert len(fake_smtp.received) == 10


@pytest.mark.parametrize(
    "setup",
    [
        lambda f: None,
        lambda f: setattr(f, "reject_rcpt", {"user1@example.com", "user4@example.com"}),
        lambda f: (setattr(f, "fail_first_n", 1), setattr(f, "fail_at", "data")),
        lambda f: setattr(f, "drop_on", {"user2@example.com", "user5@example.com"}),
    ],
    ids=["clean", "550s", "451-at-data", "drops"],
)
def test_invariant_at_most_one_delivery_per_recipient(session_factory, settings, fake_smtp, setup):
    setup(fake_smtp)
    cid = make_campaign(session_factory, settings, EMAILS)
    new_worker(cid, fake_smtp, session_factory, settings).run()
    # a second full run (as if the user pressed Resume with nothing pending) sends nothing new
    before = len(fake_smtp.received)
    new_worker(cid, fake_smtp, session_factory, settings).run()
    assert len(fake_smtp.received) == before
    assert_at_most_once(fake_smtp)
    assert_correct_attachments(fake_smtp)
