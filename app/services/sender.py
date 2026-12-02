"""The campaign send loop: one worker thread per running campaign.

Guarantees:
* write-before-send: a recipient is marked `sending` (committed) before any SMTP traffic,
  so a crash can only ever leave a row in `sending`, which recovery turns into `unknown`;
* a recipient is never re-sent after an `unknown` outcome (the user decides);
* SMTP credentials live only in this object's memory and are dropped when it ends.
"""

import logging
import random
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.enums import CampaignState, RecipientStatus
from app.models import Campaign, Recipient, utcnow
from app.schemas import SmtpSettings
from app.services.mailer import (
    ConnectFailure,
    MailerSession,
    Outcome,
    SendResult,
    build_message,
    certificate_path,
)

log = logging.getLogger(__name__)

# publish(campaign_id, event_name, data) -- wired to the SSE bus in a later step
Publisher = Callable[[str, str, dict], None]

INTERRUPTED_MESSAGE = "interrupted during send; verify manually"


def _noop_publish(campaign_id: str, event: str, data: dict) -> None:
    return None


class WorkerAlreadyRunning(RuntimeError):
    pass


@dataclass(frozen=True)
class _Claimed:
    id: int
    email: str
    name: str
    certificate_file: str


def recipient_event(r: Recipient) -> dict:
    return {
        "id": r.id,
        "email": r.email,
        "name": r.name,
        "status": r.status,
        "error": r.error,
        "updated_at": r.updated_at.isoformat() if r.updated_at else None,
    }


class CampaignWorker(threading.Thread):
    def __init__(
        self,
        campaign_id: str,
        smtp: SmtpSettings,
        session_factory: sessionmaker[Session],
        settings: Settings,
        publish: Publisher = _noop_publish,
        on_exit: Callable[["CampaignWorker"], None] | None = None,
    ):
        super().__init__(name=f"campaign-{campaign_id[:8]}", daemon=True)
        self.campaign_id = campaign_id
        self._smtp: SmtpSettings | None = smtp
        self._sf = session_factory
        self._settings = settings
        self._publish = publish
        self._on_exit = on_exit
        self._pause = threading.Event()
        self._mailer: MailerSession | None = None

    # ------------------------------------------------------------------ control

    def request_pause(self) -> None:
        """Ask the worker to stop after the send currently in progress."""
        self._pause.set()

    # --------------------------------------------------------------------- run

    def run(self) -> None:
        try:
            self._run()
        except Exception as exc:  # last-resort guard: never die silently
            log.exception("worker for campaign %s crashed", self.campaign_id)
            self._finish(
                CampaignState.STOPPED_ERROR, f"internal error: {type(exc).__name__}: {exc}"
            )
        finally:
            # drop credentials and the connection (BaseException, e.g. a hard kill,
            # deliberately leaves DB rows untouched; startup recovery handles them)
            if self._mailer is not None:
                self._mailer.close()
                self._mailer._password = ""  # noqa: SLF001
            self._mailer = None
            self._smtp = None
            if self._on_exit:
                self._on_exit(self)

    def _run(self) -> None:
        assert self._smtp is not None
        with self._sf() as s:
            campaign = s.get(Campaign, self.campaign_id)
            if campaign is None:
                log.error("campaign %s vanished", self.campaign_id)
                return
            subject, body, delay = campaign.subject, campaign.body, campaign.delay_seconds
            if campaign.state != CampaignState.RUNNING:
                campaign.state = CampaignState.RUNNING.value
                campaign.last_error = None
                campaign.started_at = campaign.started_at or utcnow()
                s.commit()
        self._emit_state(CampaignState.RUNNING)
        self._mailer = MailerSession(self._smtp, self._settings.smtp_timeout_seconds)

        if not self._connect_initial():
            return

        while not self._pause.is_set():
            rec = self._claim_next()
            if rec is None:
                self._finish(CampaignState.DONE)
                return
            if self._deliver(rec, subject, body) is Outcome.FATAL:
                return
            if self._pause.wait(delay):
                break
        self._finish(CampaignState.PAUSED)

    # ---------------------------------------------------------------- connecting

    def _backoff(self, attempt: int) -> float:
        base = self._settings.retry_backoff_base_seconds * (2**attempt)
        return base + random.uniform(0, self._settings.retry_jitter_seconds)  # noqa: S311

    def _connect_initial(self) -> bool:
        assert self._mailer is not None
        for attempt in range(self._settings.max_retries + 1):
            try:
                self._mailer.connect()
                return True
            except ConnectFailure as exc:
                if exc.outcome is Outcome.FATAL:  # e.g. wrong password: say so plainly
                    self._finish(CampaignState.STOPPED_ERROR, exc.detail)
                    return False
                if attempt >= self._settings.max_retries:
                    self._finish(CampaignState.STOPPED_ERROR, f"could not connect: {exc.detail}")
                    return False
                log.warning("connect attempt %d failed: %s", attempt + 1, exc.detail)
                time.sleep(self._backoff(attempt))
        return False

    # ------------------------------------------------------------------ one send

    def _deliver(self, rec: _Claimed, subject: str, body: str) -> Outcome:
        """Send to one recipient (with transient retries). Returns the final outcome."""
        assert self._mailer is not None and self._smtp is not None
        attempt = 0
        while True:
            try:
                result = self._attempt(rec, subject, body)
            except Exception as exc:
                log.exception("unexpected error sending to recipient %s", rec.id)
                result = SendResult(Outcome.FAILED, None, f"{type(exc).__name__}: {exc}")

            if result.outcome is Outcome.SENT:
                self._mark(rec.id, RecipientStatus.SENT, None, result, sent=True)
            elif result.outcome is Outcome.FAILED:
                self._mark(rec.id, RecipientStatus.FAILED, result.detail, result)
            elif result.outcome is Outcome.UNKNOWN:
                self._mark(rec.id, RecipientStatus.UNKNOWN, result.detail, result)
            elif result.outcome is Outcome.FATAL:
                self._mark(rec.id, RecipientStatus.PENDING, None, result, undo_attempt=True)
                self._finish(CampaignState.STOPPED_ERROR, result.detail)
            else:  # TRANSIENT
                if attempt >= self._settings.max_retries:
                    detail = f"temporary error, retries exhausted: {result.detail}"
                    self._mark(rec.id, RecipientStatus.FAILED, detail, result)
                    return Outcome.FAILED
                log.info("transient error for %s, retrying: %s", rec.id, result.detail)
                time.sleep(self._backoff(attempt))
                attempt += 1
                self._bump_attempts(rec.id)
                continue
            return result.outcome

    def _attempt(self, rec: _Claimed, subject: str, body: str) -> SendResult:
        assert self._mailer is not None and self._smtp is not None
        try:
            path = certificate_path(
                self._settings.upload_dir, self.campaign_id, rec.certificate_file
            )
            msg = build_message(
                from_address=self._smtp.from_address,
                from_name=self._smtp.from_name,
                to_address=rec.email,
                to_name=rec.name,
                subject=subject,
                body=body,
                certificate=path,
            )
        except (OSError, ValueError) as exc:
            return SendResult(Outcome.FAILED, None, f"cannot prepare message: {exc}")
        try:
            self._mailer.ensure_connected()
        except ConnectFailure as exc:
            return SendResult(exc.outcome, exc.smtp_code, exc.detail)
        return self._mailer.send(msg)

    # ------------------------------------------------------------------ database

    def _claim_next(self) -> _Claimed | None:
        """Atomically mark the next pending row `sending` (write-before-send)."""
        while True:
            with self._sf() as s:
                row = s.scalars(
                    select(Recipient)
                    .where(
                        Recipient.campaign_id == self.campaign_id,
                        Recipient.status == RecipientStatus.PENDING.value,
                    )
                    .order_by(Recipient.row_number)
                    .limit(1)
                ).first()
                if row is None:
                    return None
                claimed = s.execute(
                    update(Recipient)
                    .where(
                        Recipient.id == row.id, Recipient.status == RecipientStatus.PENDING.value
                    )
                    .values(
                        status=RecipientStatus.SENDING.value,
                        attempts=Recipient.attempts + 1,
                        error=None,
                        updated_at=utcnow(),
                    )
                ).rowcount
                s.commit()
                if claimed != 1:
                    continue  # lost a race; look again
                s.refresh(row)
                self._publish(self.campaign_id, "recipient", recipient_event(row))
                return _Claimed(row.id, row.email, row.name, row.certificate_file)

    def _mark(
        self,
        rec_id: int,
        status: RecipientStatus,
        error: str | None,
        result: SendResult,
        *,
        sent: bool = False,
        undo_attempt: bool = False,
    ) -> None:
        with self._sf() as s:
            row = s.get(Recipient, rec_id)
            if row is None:
                return
            row.status = status.value
            row.error = error
            row.smtp_code = result.smtp_code
            row.message_id = result.message_id
            if sent:
                row.sent_at = datetime.now(UTC)
            if undo_attempt:
                row.attempts = max(0, row.attempts - 1)
                row.smtp_code = None
            s.commit()
            self._publish(self.campaign_id, "recipient", recipient_event(row))

    def _bump_attempts(self, rec_id: int) -> None:
        with self._sf() as s:
            s.execute(
                update(Recipient)
                .where(Recipient.id == rec_id)
                .values(attempts=Recipient.attempts + 1, updated_at=utcnow())
            )
            s.commit()

    def _finish(self, state: CampaignState, last_error: str | None = None) -> None:
        with self._sf() as s:
            campaign = s.get(Campaign, self.campaign_id)
            if campaign is None:
                return
            campaign.state = state.value
            campaign.last_error = last_error
            if state is CampaignState.DONE:
                campaign.finished_at = utcnow()
            s.commit()
        self._emit_state(state, last_error)
        log.info("campaign %s -> %s %s", self.campaign_id, state.value, last_error or "")

    def _emit_state(self, state: CampaignState, last_error: str | None = None) -> None:
        self._publish(
            self.campaign_id, "campaign_state", {"state": state.value, "last_error": last_error}
        )


class WorkerRegistry:
    """Tracks live workers; guarantees at most one per campaign."""

    def __init__(self, publish: Publisher = _noop_publish):
        self.lock = threading.RLock()
        self.publish = publish
        self._workers: dict[str, CampaignWorker] = {}

    def get(self, campaign_id: str) -> CampaignWorker | None:
        with self.lock:
            worker = self._workers.get(campaign_id)
            return worker if worker is not None and worker.is_alive() else None

    def is_running(self, campaign_id: str) -> bool:
        return self.get(campaign_id) is not None

    def start(self, worker: CampaignWorker) -> None:
        with self.lock:
            if self.is_running(worker.campaign_id):
                raise WorkerAlreadyRunning(worker.campaign_id)
            self._workers[worker.campaign_id] = worker
            worker.start()

    def forget(self, worker: CampaignWorker) -> None:
        with self.lock:
            if self._workers.get(worker.campaign_id) is worker:
                del self._workers[worker.campaign_id]

    def shutdown(self, timeout: float = 30.0) -> None:
        """Ask every worker to pause after its current send, then wait for them."""
        with self.lock:
            workers = list(self._workers.values())
        for w in workers:
            w.request_pause()
        deadline = time.monotonic() + timeout
        for w in workers:
            w.join(max(0.0, deadline - time.monotonic()))


def recover_interrupted(session_factory: sessionmaker[Session]) -> tuple[int, int]:
    """Startup recovery. Rows left `sending` become `unknown`; `running` campaigns
    become `paused`. Returns (recipients_changed, campaigns_changed)."""
    with session_factory() as s:
        recipients = s.execute(
            update(Recipient)
            .where(Recipient.status == RecipientStatus.SENDING.value)
            .values(
                status=RecipientStatus.UNKNOWN.value,
                error=INTERRUPTED_MESSAGE,
                updated_at=utcnow(),
            )
        ).rowcount
        campaigns = s.execute(
            update(Campaign)
            .where(Campaign.state == CampaignState.RUNNING.value)
            .values(state=CampaignState.PAUSED.value)
        ).rowcount
        s.commit()
    if recipients or campaigns:
        log.warning(
            "recovery: %d interrupted recipient(s) marked unknown, %d campaign(s) paused",
            recipients,
            campaigns,
        )
    return recipients, campaigns
