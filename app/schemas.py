"""Pydantic request/response models."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict


class Counts(BaseModel):
    total: int = 0
    pending: int = 0
    sending: int = 0
    sent: int = 0
    failed: int = 0
    invalid: int = 0
    unknown: int = 0


class CampaignOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    subject: str
    body: str
    state: str
    last_error: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    delay_seconds: float
    counts: Counts


class ValidationSummary(BaseModel):
    total: int
    ready: int
    invalid: int
    reasons: dict[str, int]  # reason key -> number of invalid rows
    warnings: int  # certificate files shared by several recipients


class CampaignCreated(BaseModel):
    campaign_id: str
    summary: ValidationSummary


class RecipientOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    row_number: int
    email: str
    name: str
    certificate_file: str
    status: str
    error: str | None
    attempts: int
    smtp_code: int | None
    message_id: str | None
    sent_at: datetime | None
    updated_at: datetime


class RecipientPage(BaseModel):
    items: list[RecipientOut]
    total: int
    limit: int
    offset: int
