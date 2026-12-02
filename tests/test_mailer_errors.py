import smtplib
import socket

import pytest

from app.schemas import SmtpSettings
from app.services.mailer import (
    ConnectFailure,
    MailerSession,
    Outcome,
    build_message,
    certificate_path,
    classify_exception,
    personalize,
    redact,
)
from app.services.mailer import (
    test_connection as check_connection,
)
from tests.fake_smtp import PASSWORD


@pytest.fixture
def cert(tmp_path):
    path = tmp_path / "ayesha_khan.pdf"
    path.write_bytes(b"%PDF-1.4 fake")
    return path


def msg_for(cert, to="ayesha@example.com", name="Ayesha", body="Dear {name},\nWell done."):
    return build_message(
        from_address="certs@example.org",
        from_name="Cert Team",
        to_address=to,
        to_name=name,
        subject="Your certificate",
        body=body,
        certificate=cert,
    )


@pytest.fixture
def session(smtp_settings):
    s = MailerSession(smtp_settings, timeout=5)
    s.ensure_connected()
    yield s
    s.close()


# ------------------------------------------------------------------ message building


def test_message_has_attachment_with_type_and_filename(cert):
    msg = msg_for(cert)
    (att,) = list(msg.iter_attachments())
    assert att.get_filename() == "ayesha_khan.pdf"
    assert att.get_content_type() == "application/pdf"
    assert att.get_content() == b"%PDF-1.4 fake"
    assert msg["Message-ID"].startswith("<") and "@example.org" in msg["Message-ID"]


def test_message_ids_are_unique(cert):
    assert msg_for(cert)["Message-ID"] != msg_for(cert)["Message-ID"]


def test_personalize_replaces_only_the_literal_token():
    assert personalize("Hi {name}, {0} {other} {name}", "A{b}") == "Hi A{b}, {0} {other} A{b}"
    msg_body = personalize("Total: {x:>5} {name}", "Ayesha")
    assert msg_body == "Total: {x:>5} Ayesha"


@pytest.mark.parametrize("field", ["to_name", "subject", "to_address", "from_name"])
def test_line_breaks_rejected_in_headers(cert, field):
    args = dict(
        from_address="certs@example.org",
        from_name="Team",
        to_address="a@example.com",
        to_name="A",
        subject="S",
        body="b",
        certificate=cert,
    )
    args[field] = "x\r\nBcc: evil@example.com"
    with pytest.raises(ValueError, match="line break"):
        build_message(**args)


def test_certificate_path_stays_inside_campaign_folder(tmp_path):
    folder = tmp_path / "cid"
    folder.mkdir()
    (folder / "a.pdf").write_bytes(b"x")
    (tmp_path / "secret.pdf").write_bytes(b"x")
    assert certificate_path(tmp_path, "cid", "a.pdf").name == "a.pdf"
    with pytest.raises(ValueError, match="escapes"):
        certificate_path(tmp_path, "cid", "../secret.pdf")
    with pytest.raises(FileNotFoundError):
        certificate_path(tmp_path, "cid", "nope.pdf")


# ------------------------------------------------------------ classification (unit)


def test_classify_timeout_depends_on_data_phase():
    assert classify_exception(TimeoutError("t"), data_started=False).outcome == Outcome.TRANSIENT
    assert classify_exception(TimeoutError("t"), data_started=True).outcome == Outcome.UNKNOWN
    disc = smtplib.SMTPServerDisconnected("gone")
    assert classify_exception(disc, True).outcome == Outcome.UNKNOWN
    assert classify_exception(disc, False).outcome == Outcome.TRANSIENT
    assert classify_exception(ConnectionResetError(), True).outcome == Outcome.UNKNOWN


def test_classify_by_code_and_type():
    assert classify_exception(smtplib.SMTPDataError(554, b"no"), True).outcome == Outcome.FAILED
    assert (
        classify_exception(smtplib.SMTPDataError(451, b"later"), True).outcome == Outcome.TRANSIENT
    )
    assert (
        classify_exception(smtplib.SMTPAuthenticationError(535, b"bad"), False).outcome
        == Outcome.FATAL
    )
    assert (
        classify_exception(smtplib.SMTPSenderRefused(553, b"x", "a@b"), False).outcome
        == Outcome.FATAL
    )
    refused = smtplib.SMTPRecipientsRefused({"a@b.c": (550, b"nope")})
    assert classify_exception(refused, False).outcome == Outcome.FAILED
    greylist = smtplib.SMTPRecipientsRefused({"a@b.c": (451, b"later")})
    assert classify_exception(greylist, False).outcome == Outcome.TRANSIENT


def test_classify_unexpected_exception_is_failed_with_class_name():
    r = classify_exception(ValueError("boom"), False)
    assert r.outcome == Outcome.FAILED and "ValueError: boom" in r.detail


def test_redact():
    assert redact("login pw=hunter2 user=bob", "hunter2", "bob") == "login pw=*** user=***"
    assert redact("nothing", "", None or "") == "nothing"


# ---------------------------------------------------- against the fake SMTP server


def test_success(session, fake_smtp, cert):
    result = session.send(msg_for(cert))
    assert result.outcome == Outcome.SENT and result.message_id
    (got,) = fake_smtp.received
    assert got.to == "ayesha@example.com"
    assert got.body.startswith("Dear Ayesha,")
    assert got.attachments == [("ayesha_khan.pdf", "application/pdf", b"%PDF-1.4 fake")]


def test_550_is_permanent_failure(session, fake_smtp, cert):
    fake_smtp.reject_rcpt = {"ayesha@example.com"}
    result = session.send(msg_for(cert))
    assert result.outcome == Outcome.FAILED and result.smtp_code == 550
    assert "Mailbox unavailable" in result.detail
    assert fake_smtp.deliveries("ayesha@example.com") == 0
    # the connection is still usable for the next recipient
    assert session.send(msg_for(cert, to="bilal@example.com", name="Bilal")).outcome == Outcome.SENT


@pytest.mark.parametrize("where", ["rcpt", "data"])
def test_451_is_transient_then_succeeds(session, fake_smtp, cert, where):
    fake_smtp.fail_first_n, fake_smtp.fail_at = 2, where
    m = msg_for(cert)
    outcomes = []
    for _ in range(3):
        session.ensure_connected()
        outcomes.append(session.send(m))
    assert [o.outcome for o in outcomes] == [Outcome.TRANSIENT, Outcome.TRANSIENT, Outcome.SENT]
    assert outcomes[0].smtp_code == 451
    assert fake_smtp.deliveries("ayesha@example.com") == 1


def test_connection_drop_after_data_is_unknown_and_not_retried(session, fake_smtp, cert):
    fake_smtp.drop_on = {"ayesha@example.com"}
    result = session.send(msg_for(cert))
    assert result.outcome == Outcome.UNKNOWN
    assert "verify manually" in result.detail
    assert fake_smtp.deliveries("ayesha@example.com") == 1  # the server did get it once
    # the session recovers for the next recipient without resending the first
    session.ensure_connected()
    assert session.send(msg_for(cert, to="bilal@example.com", name="Bilal")).outcome == Outcome.SENT
    assert fake_smtp.deliveries("ayesha@example.com") == 1


def test_sender_refused_is_fatal(smtp_settings, fake_smtp, cert):
    fake_smtp.reject_sender = True
    s = MailerSession(smtp_settings, timeout=5)
    s.ensure_connected()
    try:
        result = s.send(msg_for(cert))
    finally:
        s.close()
    assert result.outcome == Outcome.FATAL and result.smtp_code == 553


def test_login_failure_is_fatal_and_never_leaks_password(smtp_settings, fake_smtp):
    fake_smtp.reject_login = True
    s = MailerSession(smtp_settings, timeout=5)
    with pytest.raises(ConnectFailure) as err:
        s.connect()
    assert err.value.outcome == Outcome.FATAL
    assert err.value.smtp_code == 535
    assert PASSWORD not in err.value.detail and PASSWORD not in repr(smtp_settings)


def test_wrong_password_is_fatal(smtp_settings):
    bad = SmtpSettings(**{**smtp_settings.model_dump(), "password": "wrong"})
    with pytest.raises(ConnectFailure) as err:
        MailerSession(bad, timeout=5).connect()
    assert err.value.outcome == Outcome.FATAL


def test_unreachable_server_is_transient():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]  # nothing listening once closed
    cfg = SmtpSettings(host="127.0.0.1", port=port, security="none", from_address="a@example.org")
    with pytest.raises(ConnectFailure) as err:
        MailerSession(cfg, timeout=2).connect()
    assert err.value.outcome == Outcome.TRANSIENT


def test_reconnects_when_connection_died(session, fake_smtp, cert):
    session.server.sock.close()  # simulate a dead connection
    session.ensure_connected()
    assert session.send(msg_for(cert)).outcome == Outcome.SENT


def test_test_connection_sends_nothing(smtp_settings, fake_smtp):
    assert check_connection(smtp_settings, 5) == (True, None)
    assert fake_smtp.received == []
    fake_smtp.reject_login = True
    ok, error = check_connection(smtp_settings, 5)
    assert not ok and "authentication failed" in error and PASSWORD not in error
