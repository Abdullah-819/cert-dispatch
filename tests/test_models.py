import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import Base, make_engine
from app.models import Campaign, Recipient


@pytest.fixture
def session(tmp_path):
    engine = make_engine(f"sqlite:///{tmp_path / 't.db'}")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        yield s
    engine.dispose()


def new_campaign(s):
    c = Campaign(name="n", subject="s", body="b")
    s.add(c)
    s.flush()
    return c


def test_wal_enabled(session):
    assert session.execute(__import__("sqlalchemy").text("pragma journal_mode")).scalar() == "wal"


def test_duplicate_live_email_rejected(session):
    c = new_campaign(session)
    session.add(Recipient(campaign_id=c.id, row_number=1, email="a@x.com"))
    session.commit()
    session.add(Recipient(campaign_id=c.id, row_number=2, email="a@x.com"))
    with pytest.raises(IntegrityError):
        session.commit()


def test_invalid_duplicate_row_allowed(session):
    c = new_campaign(session)
    session.add(Recipient(campaign_id=c.id, row_number=1, email="a@x.com"))
    session.add(Recipient(campaign_id=c.id, row_number=2, email="a@x.com", status="invalid"))
    session.commit()


def test_same_email_in_different_campaigns_ok(session):
    for _ in range(2):
        c = new_campaign(session)
        session.add(Recipient(campaign_id=c.id, row_number=1, email="a@x.com"))
    session.commit()
