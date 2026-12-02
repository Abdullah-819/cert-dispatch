"""Pydantic request/response models."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from app.services.validators import normalize_email


class SmtpSettings(BaseModel):
    """SMTP details sent with Start/Resume/Test. Held in memory only, never persisted."""

    host: str = Field(min_length=1, max_length=255)
    port: int = Field(ge=1, le=65535)
    security: Literal["ssl", "starttls", "none"] = "starttls"
    username: str = Field(default="", max_length=320)
    password: SecretStr = SecretStr("")
    from_address: str
    from_name: str = Field(default="", max_length=200)
    delay_seconds: float | None = Field(default=None, ge=0, le=3600)

    @field_validator("host", "username", "from_name")
    @classmethod
    def _no_line_breaks(cls, v: str) -> str:
        if "\r" in v or "\n" in v:
            raise ValueError("must not contain line breaks")
        return v.strip()

    @field_validator("from_address")
    @classmethod
    def _valid_from(cls, v: str) -> str:
        email, err = normalize_email(v)
        if err or email is None:
            raise ValueError(err or "invalid email")
        return email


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
