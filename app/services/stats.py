"""Per-campaign counters and progress, shared by the REST API and the live event stream."""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Campaign, Recipient
from app.schemas import Counts


def campaign_counts(session: Session, campaign_id: str) -> Counts:
    rows = session.execute(
        select(Recipient.status, func.count())
        .where(Recipient.campaign_id == campaign_id)
        .group_by(Recipient.status)
    ).all()
    counts = Counts()
    for status, n in rows:
        setattr(counts, status, n)
    counts.total = sum(n for _, n in rows)
    return counts


def progress_percent(counts: Counts) -> int:
    """Share of recipients that need no further automatic work: sent, failed, unknown or
    invalid. Pending and in-flight rows are the remainder."""
    if counts.total == 0:
        return 0
    done = counts.sent + counts.failed + counts.unknown + counts.invalid
    return round(100 * done / counts.total)


def counts_payload(session: Session, campaign_id: str) -> dict | None:
    """The `counts` SSE event: all counters, campaign state and progress %."""
    campaign = session.get(Campaign, campaign_id)
    if campaign is None:
        return None
    counts = campaign_counts(session, campaign_id)
    return counts.model_dump() | {"state": campaign.state, "progress": progress_percent(counts)}
