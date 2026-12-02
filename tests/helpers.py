"""Shared helpers for sender/recovery/API tests."""

import time

from sqlalchemy import select

from app.models import Campaign, Recipient
from app.schemas import SmtpSettings
from app.services.sender import CampaignWorker
from tests.fake_smtp import PASSWORD, USER, FakeSMTP


def make_campaign(session_factory, settings, emails, *, delay=0.0, state="running"):
    """Insert a campaign with one pending recipient per email, each with its own certificate."""
    from pathlib import Path

    with session_factory() as s:
        c = Campaign(
            name="T",
            subject="Your certificate",
            body="Dear {name}, congratulations.",
            state=state,
            delay_seconds=delay,
        )
        s.add(c)
        s.flush()
        folder = Path(settings.upload_dir) / c.id
        folder.mkdir(parents=True, exist_ok=True)
        for i, email in enumerate(emails, start=2):
            filename = f"{email.split('@')[0]}.pdf"
            (folder / filename).write_bytes(f"%PDF for {email}".encode())
            s.add(
                Recipient(
                    campaign_id=c.id,
                    row_number=i,
                    email=email,
                    name=email.split("@")[0].title(),
                    certificate_file=filename,
                )
            )
        s.commit()
        return c.id


def smtp_for(fake: FakeSMTP, **over) -> SmtpSettings:
    base = dict(
        host=fake.host,
        port=fake.port,
        security="none",
        username=USER,
        password=PASSWORD,
        from_address="certs@example.org",
        from_name="Cert Team",
    )
    return SmtpSettings(**(base | over))


def new_worker(campaign_id, fake, session_factory, settings, **smtp_over):
    return CampaignWorker(campaign_id, smtp_for(fake, **smtp_over), session_factory, settings)


def statuses(session_factory, campaign_id) -> dict[str, str]:
    with session_factory() as s:
        rows = s.scalars(select(Recipient).where(Recipient.campaign_id == campaign_id)).all()
        return {r.email: r.status for r in rows}


def recipient(session_factory, campaign_id, email) -> Recipient:
    with session_factory() as s:
        return s.scalars(
            select(Recipient).where(Recipient.campaign_id == campaign_id, Recipient.email == email)
        ).one()


def campaign(session_factory, campaign_id) -> Campaign:
    with session_factory() as s:
        return s.get(Campaign, campaign_id)


def wait_for(predicate, timeout=15.0, interval=0.02):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False


def assert_at_most_once(fake: FakeSMTP):
    """THE invariant: no recipient ever receives more than one delivery."""
    counts = {}
    for r in fake.received:
        counts[r.to] = counts.get(r.to, 0) + 1
    dupes = {k: v for k, v in counts.items() if v > 1}
    assert not dupes, f"duplicate deliveries: {dupes}"
    ids = [r.message_id for r in fake.received]
    assert len(ids) == len(set(ids)), "a Message-ID was delivered twice"


def assert_correct_attachments(fake: FakeSMTP):
    """Each delivery carries the certificate that belongs to that recipient."""
    for r in fake.received:
        local = r.to.split("@")[0]
        assert [a[0] for a in r.attachments] == [f"{local}.pdf"]
        assert r.attachments[0][2] == f"%PDF for {r.to}".encode()
        assert r.body.startswith(f"Dear {local.title()},")
