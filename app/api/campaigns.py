"""Campaign endpoints: create (upload + validate), list, get, export."""

import csv
import io
import logging
import re
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db import get_session
from app.enums import RecipientStatus
from app.models import Campaign, Recipient
from app.schemas import CampaignCreated, CampaignOut, Counts, SmtpSettings, ValidationSummary
from app.services.certificates import (
    CertificateError,
    match_certificates,
    remove_store,
    save_uploads,
)
from app.services.csv_parser import CsvError, parse_csv
from app.services.mailer import test_connection
from app.services.validators import check_header_safe, neutralize_csv_cell

log = logging.getLogger(__name__)
router = APIRouter(prefix="/campaigns", tags=["campaigns"])

EXPORT_COLUMNS = ["row_number", "email", "name", "certificate", "status", "smtp_code", "error"]
DEFAULT_EXPORT_STATUSES = "failed,invalid,unknown"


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


def get_campaign_or_404(session: Session, campaign_id: str) -> Campaign:
    campaign = session.get(Campaign, campaign_id)
    if campaign is None:
        raise HTTPException(404, "campaign not found")
    return campaign


def to_out(session: Session, campaign: Campaign) -> CampaignOut:
    data = CampaignOut.model_validate(
        {c.name: getattr(campaign, c.name) for c in Campaign.__table__.columns}
        | {"counts": campaign_counts(session, campaign.id)}
    )
    return data


def parse_statuses(raw: str) -> list[str]:
    statuses = [s.strip().lower() for s in raw.split(",") if s.strip()]
    valid = {s.value for s in RecipientStatus}
    bad = [s for s in statuses if s not in valid]
    if bad or not statuses:
        raise HTTPException(400, f"unknown status: {', '.join(bad) or '(none given)'}")
    return statuses


def _read_upload(upload: UploadFile, limit: int) -> bytes:
    data = upload.file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(413, f"{upload.filename or 'upload'} exceeds the upload size limit")
    return data


@router.post("", response_model=CampaignCreated, status_code=201)
def create_campaign(
    name: str = Form(..., max_length=200),
    subject: str = Form(..., max_length=998),
    body: str = Form(...),
    csv_file: UploadFile = File(..., alias="csv"),
    certificates: list[UploadFile] = File(default=[]),
    zip_file: UploadFile | None = File(default=None, alias="zip"),
    delay_seconds: float | None = Form(default=None, ge=0, le=3600),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> CampaignCreated:
    name, subject = name.strip(), subject.strip()
    if not name or not subject or not body.strip():
        raise HTTPException(422, "name, subject and body must not be empty")
    for field, value in (("name", name), ("subject", subject)):
        if msg := check_header_safe(value, field):
            raise HTTPException(422, msg)

    budget = settings.max_upload_bytes
    csv_data = _read_upload(csv_file, budget)
    budget -= len(csv_data)
    uploads: list[tuple[str, bytes]] = []
    for upload in [*certificates, *([zip_file] if zip_file else [])]:
        if not upload.filename:
            continue
        data = _read_upload(upload, budget)
        budget -= len(data)
        uploads.append((upload.filename, data))

    try:
        rows = parse_csv(csv_data)
    except CsvError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not rows:
        raise HTTPException(400, "CSV has no data rows")

    campaign = Campaign(
        id=str(uuid.uuid4()),
        name=name,
        subject=subject,
        body=body,
        delay_seconds=settings.default_delay_seconds if delay_seconds is None else delay_seconds,
    )
    dest = Path(settings.upload_dir) / campaign.id
    allowed = set(settings.allowed_extensions)
    try:
        store = save_uploads(
            uploads,
            dest,
            allowed,
            max_entry=settings.max_certificate_mb * 1024 * 1024,
            max_total=settings.max_upload_bytes,
        )
    except CertificateError as exc:
        remove_store(dest)
        raise HTTPException(400, str(exc)) from exc

    warnings = match_certificates(rows, store, allowed)

    reasons: dict[str, int] = {}
    for row in rows:
        if row.reason:
            reasons[row.reason] = reasons.get(row.reason, 0) + 1
        stored = store.files.get(row.certificate.lower()) if row.valid else None
        session.add(
            Recipient(
                campaign_id=campaign.id,
                row_number=row.row_number,
                email=row.email[:320],
                name=row.name[:200],
                certificate_file=(stored.name if stored else row.certificate)[:255],
                status=(RecipientStatus.PENDING if row.valid else RecipientStatus.INVALID).value,
                error=row.error,
            )
        )
    session.add(campaign)
    try:
        session.commit()
    except Exception:
        session.rollback()
        remove_store(dest)
        log.exception("failed to save campaign")
        raise HTTPException(500, "could not save campaign") from None

    ready = sum(1 for r in rows if r.valid)
    summary = ValidationSummary(
        total=len(rows),
        ready=ready,
        invalid=len(rows) - ready,
        reasons=reasons,
        warnings=warnings,
    )
    log.info("campaign %s created: %d ready, %d invalid", campaign.id, ready, summary.invalid)
    return CampaignCreated(campaign_id=campaign.id, summary=summary)


@router.get("", response_model=list[CampaignOut])
def list_campaigns(session: Session = Depends(get_session)) -> list[CampaignOut]:
    campaigns = session.scalars(select(Campaign).order_by(Campaign.created_at.desc())).all()
    return [to_out(session, c) for c in campaigns]


@router.get("/{campaign_id}", response_model=CampaignOut)
def get_campaign(campaign_id: str, session: Session = Depends(get_session)) -> CampaignOut:
    return to_out(session, get_campaign_or_404(session, campaign_id))


@router.post("/{campaign_id}/test-smtp")
def test_smtp(
    campaign_id: str,
    smtp: SmtpSettings,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> dict[str, object]:
    """Connect, authenticate and quit. Nothing is sent and nothing is stored."""
    get_campaign_or_404(session, campaign_id)
    ok, error = test_connection(smtp, settings.smtp_timeout_seconds)
    return {"ok": ok, "error": error}


@router.get("/{campaign_id}/export")
def export_campaign(
    campaign_id: str,
    status: str = Query(default=DEFAULT_EXPORT_STATUSES),
    session: Session = Depends(get_session),
) -> Response:
    campaign = get_campaign_or_404(session, campaign_id)
    statuses = parse_statuses(status)
    recipients = session.scalars(
        select(Recipient)
        .where(Recipient.campaign_id == campaign_id, Recipient.status.in_(statuses))
        .order_by(Recipient.row_number)
    ).all()

    buf = io.StringIO(newline="")
    writer = csv.writer(buf)
    writer.writerow(EXPORT_COLUMNS)
    for r in recipients:
        writer.writerow(
            neutralize_csv_cell(v)
            for v in (
                r.row_number,
                r.email,
                r.name,
                r.certificate_file,
                r.status,
                r.smtp_code,
                r.error,
            )
        )
    safe_name = re.sub(r"[^A-Za-z0-9_-]+", "_", campaign.name).strip("_") or "campaign"
    filename = f"{safe_name}_{'-'.join(statuses)}.csv"
    return Response(
        content="﻿" + buf.getvalue(),  # BOM so Excel reads UTF-8 correctly
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
