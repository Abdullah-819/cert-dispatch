"""Build certificate emails, talk SMTP, and classify every outcome.

Safety rule: once the DATA command has been issued, the server may have accepted the
message. A connection failure from that point on is reported as UNKNOWN, never as
something retryable, so a recipient can never be mailed twice by accident.
"""

import contextlib
import logging
import mimetypes
import smtplib
import ssl
from dataclasses import dataclass
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import make_msgid
from enum import StrEnum
from pathlib import Path

from app.schemas import SmtpSettings
from app.services.validators import check_header_safe

log = logging.getLogger(__name__)


class Outcome(StrEnum):
    SENT = "sent"
    FAILED = "failed"  # permanent; do not retry
    TRANSIENT = "transient"  # safe to retry: message was not transmitted/accepted
    UNKNOWN = "unknown"  # may have been delivered; never retry automatically
    FATAL = "fatal"  # auth / sender problem: stop the whole campaign


@dataclass
class SendResult:
    outcome: Outcome
    smtp_code: int | None = None
    detail: str | None = None
    message_id: str | None = None


class ConnectFailure(Exception):
    """Could not connect, handshake or authenticate. Nothing was sent."""

    def __init__(self, outcome: Outcome, detail: str, smtp_code: int | None = None):
        super().__init__(detail)
        self.outcome = outcome
        self.detail = detail
        self.smtp_code = smtp_code


# ----------------------------------------------------------------- message building


def certificate_path(upload_dir: str | Path, campaign_id: str, filename: str) -> Path:
    """Resolve a certificate inside the campaign's folder; refuse anything outside it."""
    base = (Path(upload_dir) / campaign_id).resolve()
    path = (base / filename).resolve()
    if path.parent != base:
        raise ValueError(f"certificate path escapes the campaign folder: {filename!r}")
    if not path.is_file():
        raise FileNotFoundError(f"certificate file is missing: {filename}")
    return path


def personalize(body: str, name: str) -> str:
    """Replace only the literal token {name}. Never str.format on user text."""
    return body.replace("{name}", name)


def build_message(
    *,
    from_address: str,
    from_name: str,
    to_address: str,
    to_name: str,
    subject: str,
    body: str,
    certificate: Path,
) -> EmailMessage:
    for field, value in (
        ("from address", from_address),
        ("from name", from_name),
        ("to address", to_address),
        ("name", to_name),
        ("subject", subject),
    ):
        if err := check_header_safe(value, field):
            raise ValueError(err)

    msg = EmailMessage()
    msg["From"] = Address(display_name=from_name, addr_spec=from_address)
    msg["To"] = Address(display_name=to_name, addr_spec=to_address)
    msg["Subject"] = subject
    msg["Message-ID"] = make_msgid(domain=from_address.rsplit("@", 1)[-1])
    msg.set_content(personalize(body, to_name))

    ctype, encoding = mimetypes.guess_type(certificate.name)
    maintype, _, subtype = (ctype or "application/octet-stream").partition("/")
    if encoding:  # e.g. .gz: treat as opaque bytes
        maintype, subtype = "application", "octet-stream"
    msg.add_attachment(
        certificate.read_bytes(), maintype=maintype, subtype=subtype, filename=certificate.name
    )
    return msg


# ------------------------------------------------------------ errors and redaction


def redact(text: str, *secrets: str) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return text


def _text(value: object) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


def _by_code(code: int, detail: str) -> SendResult:
    outcome = Outcome.TRANSIENT if 400 <= code < 500 else Outcome.FAILED
    return SendResult(outcome, code, detail)


def classify_exception(exc: BaseException, data_started: bool) -> SendResult:
    """Map an exception raised while sending to an Outcome. Order matters: smtplib's
    exceptions all derive from OSError, so the specific ones are tested first."""
    if isinstance(exc, smtplib.SMTPSenderRefused):
        return SendResult(
            Outcome.FATAL, exc.smtp_code, f"sender refused: {exc.smtp_code} {_text(exc.smtp_error)}"
        )
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return SendResult(
            Outcome.FATAL,
            exc.smtp_code,
            f"authentication failed: {exc.smtp_code} {_text(exc.smtp_error)}",
        )
    if isinstance(exc, smtplib.SMTPNotSupportedError):
        return SendResult(Outcome.FATAL, None, f"server does not support: {exc}")
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        replies = list(exc.recipients.values())
        code = next((c for c, _ in replies if c >= 500), replies[0][0] if replies else None)
        text = _text(next((m for c, m in replies if c == code), ""))
        result = _by_code(code or 550, f"recipient refused: {text}")
        return result
    if isinstance(exc, smtplib.SMTPDataError):
        return _by_code(exc.smtp_code, f"data rejected: {_text(exc.smtp_error)}")
    if isinstance(exc, smtplib.SMTPServerDisconnected):
        return _network_failure(exc, data_started)
    if isinstance(exc, smtplib.SMTPConnectError | smtplib.SMTPHeloError):
        return SendResult(Outcome.TRANSIENT, exc.smtp_code, f"handshake failed: {_text(exc)}")
    if isinstance(exc, smtplib.SMTPResponseException):
        return _by_code(exc.smtp_code, _text(exc.smtp_error))
    if isinstance(exc, smtplib.SMTPException):
        return SendResult(Outcome.FAILED, None, f"{type(exc).__name__}: {exc}")
    if isinstance(exc, TimeoutError | OSError):  # incl. ssl.SSLError, ConnectionError
        return _network_failure(exc, data_started)
    return SendResult(Outcome.FAILED, None, f"{type(exc).__name__}: {exc}")


def _network_failure(exc: BaseException, data_started: bool) -> SendResult:
    if data_started:
        return SendResult(
            Outcome.UNKNOWN,
            None,
            f"connection lost after DATA began ({type(exc).__name__}); "
            "message may have been delivered; verify manually",
        )
    return SendResult(Outcome.TRANSIENT, None, f"connection problem: {type(exc).__name__}: {exc}")


# --------------------------------------------------------------------- SMTP session


class _Tracking:
    """Mixin: remember that the DATA command was issued on this connection."""

    data_started = False

    def putcmd(self, cmd: str, args: str = "") -> None:
        if cmd.lower() == "data":
            self.data_started = True
        super().putcmd(cmd, args)  # type: ignore[misc]


class _TrackedSMTP(_Tracking, smtplib.SMTP):
    pass


class _TrackedSMTPSSL(_Tracking, smtplib.SMTP_SSL):
    pass


class MailerSession:
    """One SMTP connection, kept alive and reconnected as needed. Credentials live only
    in this object's memory; they are never logged and are redacted from messages."""

    def __init__(self, cfg: SmtpSettings, timeout: float = 30.0):
        self.cfg = cfg
        self.timeout = timeout
        self.server: _TrackedSMTP | _TrackedSMTPSSL | None = None
        self._password = cfg.password.get_secret_value()

    def _safe(self, text: str) -> str:
        return redact(text, self._password, self.cfg.username)

    def connect(self) -> None:
        self.close()
        cfg = self.cfg
        try:
            if cfg.security == "ssl":
                server = _TrackedSMTPSSL(
                    cfg.host,
                    cfg.port,
                    timeout=self.timeout,
                    context=ssl.create_default_context(),
                )
            else:
                server = _TrackedSMTP(cfg.host, cfg.port, timeout=self.timeout)
            self.server = server
            if cfg.security == "starttls":
                server.ehlo()
                server.starttls(context=ssl.create_default_context())
            server.ehlo()
            if cfg.username:
                server.login(cfg.username, self._password)
        except Exception as exc:
            self.close()
            result = classify_exception(exc, data_started=False)
            outcome = Outcome.FATAL if result.outcome == Outcome.FATAL else Outcome.TRANSIENT
            raise ConnectFailure(
                outcome, self._safe(result.detail or str(exc)), result.smtp_code
            ) from None

    def ensure_connected(self) -> None:
        """Check the connection with NOOP; reconnect if it is gone."""
        if self.server is not None:
            try:
                if self.server.noop()[0] == 250:
                    return
            except (smtplib.SMTPException, OSError):
                pass
        self.connect()

    def send(self, msg: EmailMessage) -> SendResult:
        server = self.server
        if server is None:
            raise RuntimeError("send() called without a connection; call ensure_connected()")
        message_id = str(msg["Message-ID"])
        server.data_started = False
        try:
            server.send_message(
                msg, from_addr=self.cfg.from_address, to_addrs=[msg["To"].addresses[0].addr_spec]
            )
        except Exception as exc:
            result = classify_exception(exc, getattr(server, "data_started", False))
            result.detail = self._safe(result.detail or "")
            result.message_id = message_id
            if result.outcome in (Outcome.UNKNOWN, Outcome.TRANSIENT) and isinstance(exc, OSError):
                self.close()  # connection is dead or in an unknown state
            if result.outcome == Outcome.FAILED and not isinstance(exc, smtplib.SMTPException):
                log.exception("unexpected error while sending")
            return result
        return SendResult(Outcome.SENT, 250, None, message_id)

    def close(self) -> None:
        server, self.server = self.server, None
        if server is None:
            return
        try:
            server.quit()
        except Exception:
            with contextlib.suppress(Exception):
                server.close()


def test_connection(cfg: SmtpSettings, timeout: float = 30.0) -> tuple[bool, str | None]:
    """Connect, authenticate and quit. Sends nothing."""
    session = MailerSession(cfg, timeout)
    try:
        session.connect()
    except ConnectFailure as exc:
        return False, exc.detail
    finally:
        session.close()
    return True, None
