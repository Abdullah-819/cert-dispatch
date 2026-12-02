"""Recipient listing with status filter and search."""

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.api.campaigns import get_campaign_or_404, parse_statuses
from app.db import get_session
from app.models import Recipient
from app.schemas import RecipientOut, RecipientPage

router = APIRouter(prefix="/campaigns", tags=["recipients"])


def _like_escape(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@router.get("/{campaign_id}/recipients", response_model=RecipientPage)
def list_recipients(
    campaign_id: str,
    status: str = Query(default=""),
    q: str = Query(default="", max_length=200),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_session),
) -> RecipientPage:
    get_campaign_or_404(session, campaign_id)
    conditions = [Recipient.campaign_id == campaign_id]
    if status.strip():
        conditions.append(Recipient.status.in_(parse_statuses(status)))
    if q.strip():
        pattern = f"%{_like_escape(q.strip().lower())}%"
        conditions.append(
            or_(
                func.lower(Recipient.email).like(pattern, escape="\\"),
                func.lower(Recipient.name).like(pattern, escape="\\"),
            )
        )
    total = session.scalar(select(func.count()).select_from(Recipient).where(*conditions)) or 0
    items = session.scalars(
        select(Recipient)
        .where(*conditions)
        .order_by(Recipient.row_number)
        .limit(limit)
        .offset(offset)
    ).all()
    return RecipientPage(
        items=[RecipientOut.model_validate(r) for r in items],
        total=total,
        limit=limit,
        offset=offset,
    )
