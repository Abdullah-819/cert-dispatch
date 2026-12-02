"""A controllable fake SMTP server built on aiosmtpd, for tests."""

import socket
from collections import Counter
from dataclasses import dataclass, field
from email import message_from_bytes, policy

from aiosmtpd.controller import Controller
from aiosmtpd.smtp import AuthResult, LoginPassword

USER = "user"
PASSWORD = "s3cret-pass"


@dataclass
class Received:
    to: str
    message_id: str
    subject: str
    body: str
    attachments: list[tuple[str, str, bytes]]  # (filename, content type, bytes)


@dataclass
class FakeSMTP:
    host: str = "127.0.0.1"
    port: int = 0
    reject_rcpt: set[str] = field(default_factory=set)  # answered 550 at RCPT
    reject_sender: bool = False  # answered 553 at MAIL FROM
    reject_login: bool = False
    fail_first_n: int = 0  # per recipient: 451 for the first N attempts
    fail_at: str = "rcpt"  # where 451 is returned: "rcpt" or "data"
    drop_on: set[str] = field(default_factory=set)  # connection dies after the body arrives
    received: list[Received] = field(default_factory=list)
    attempts: Counter = field(default_factory=Counter)
    login_attempts: int = 0

    # --- aiosmtpd handler interface -------------------------------------------------
    async def handle_MAIL(self, server, session, envelope, address, mail_options):
        if self.reject_sender:
            return "553 5.1.8 Sender address rejected"
        envelope.mail_from = address
        return "250 OK"

    async def handle_RCPT(self, server, session, envelope, address, rcpt_options):
        if address in self.reject_rcpt:
            return "550 5.1.1 Mailbox unavailable"
        if self.fail_at == "rcpt" and self._temp_fail(address):
            return "451 4.7.1 Greylisted, try again later"
        envelope.rcpt_tos.append(address)
        return "250 OK"

    async def handle_DATA(self, server, session, envelope):
        rcpt = envelope.rcpt_tos[0]
        if self.fail_at == "data" and self._temp_fail(rcpt):
            return "451 4.3.0 Temporary failure, try again"
        msg = message_from_bytes(envelope.content, policy=policy.default)
        body = msg.get_body(preferencelist=("plain",))
        self.received.append(
            Received(
                to=rcpt,
                message_id=str(msg["Message-ID"]),
                subject=str(msg["Subject"]),
                body=body.get_content() if body else "",
                attachments=[
                    (p.get_filename(), p.get_content_type(), p.get_content())
                    for p in msg.iter_attachments()
                ],
            )
        )
        if rcpt in self.drop_on:
            server.transport.abort()  # message was received, but the client never hears it
            return "250 OK"
        return "250 OK queued"

    def _temp_fail(self, address: str) -> bool:
        key = (address, self.fail_at)
        self.attempts[key] += 1
        return self.attempts[key] <= self.fail_first_n

    # --- helpers for assertions -----------------------------------------------------
    def deliveries(self, address: str) -> int:
        return sum(1 for r in self.received if r.to == address)

    def total_attempts(self, address: str) -> int:
        return self.attempts[(address, self.fail_at)]

    def authenticator(self, server, session, envelope, mechanism, auth_data):
        self.login_attempts += 1
        ok = False
        if isinstance(auth_data, LoginPassword):
            ok = (
                not self.reject_login
                and auth_data.login.decode() == USER
                and auth_data.password.decode() == PASSWORD
            )
        return AuthResult(success=ok, handled=False)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_fake_smtp(**behaviour) -> tuple[FakeSMTP, Controller]:
    fake = FakeSMTP(**behaviour)
    fake.port = free_port()
    controller = Controller(
        fake,
        hostname=fake.host,
        port=fake.port,
        authenticator=fake.authenticator,
        auth_required=False,
        auth_require_tls=False,
    )
    controller.start()
    return fake, controller
