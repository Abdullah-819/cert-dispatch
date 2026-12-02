import pytest

from app.services.validators import (
    check_header_safe,
    default_name,
    extension_of,
    normalize_email,
    safe_basename,
)


def test_valid_email_is_lowercased():
    assert normalize_email("  Ayesha.Khan@Example.COM ") == ("ayesha.khan@example.com", None)


@pytest.mark.parametrize("bad", ["", "   ", "plain", "a@", "@b.com", "a b@c.com", "a@@b.com"])
def test_bad_emails_rejected(bad):
    email, err = normalize_email(bad)
    assert email is None and err


def test_email_with_line_break_rejected():
    email, err = normalize_email("a@b.com\nBcc: x@y.com")
    assert email is None and "line break" in err


def test_header_safe():
    assert check_header_safe("Hello", "subject") is None
    assert "line break" in check_header_safe("Hi\r\nBcc: x", "subject")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("a.pdf", "a.pdf"),
        ("../../etc/passwd", "passwd"),
        ("C:\\temp\\x.pdf", "x.pdf"),
        ("dir/sub/y.png", "y.png"),
        ("..", None),
        ("", None),
        ("dir/", None),
        ("bad\x00.pdf", None),
    ],
)
def test_safe_basename(raw, expected):
    assert safe_basename(raw) == expected


def test_extension_and_default_name():
    assert extension_of("A.PDF") == "pdf"
    assert extension_of("noext") == ""
    assert default_name("ayesha@example.com") == "ayesha"
