"""Status enums shared by the database, API and worker."""

from enum import StrEnum


class RecipientStatus(StrEnum):
    PENDING = "pending"
    SENDING = "sending"
    SENT = "sent"
    FAILED = "failed"
    INVALID = "invalid"
    UNKNOWN = "unknown"


class CampaignState(StrEnum):
    DRAFT = "draft"
    RUNNING = "running"
    PAUSED = "paused"
    DONE = "done"
    STOPPED_ERROR = "stopped_error"
