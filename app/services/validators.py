"""Small, pure validation helpers: emails, header safety, filenames."""

import re

from email_validator import EmailNotValidError, validate_email

_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def has_crlf(value: str) -> bool:
    return "\r" in value or "\n" in value


def check_header_safe(value: str, field: str) -> str | None:
    """Return an error message if value could inject a mail header, else None."""
    if has_crlf(value):
        return f"{field} contains a line break (header injection)"
    return None


def normalize_email(raw: str) -> tuple[str | None, str | None]:
    """Return (normalized_email, None) or (None, error). Lowercases the whole address."""
    value = (raw or "").strip()
    if not value:
        return None, "email is empty"
    if has_crlf(value):
        return None, "email contains a line break (header injection)"
    try:
        result = validate_email(value, check_deliverability=False)
    except EmailNotValidError as exc:
        return None, f"invalid email: {exc}"
    return result.normalized.lower(), None


def safe_basename(name: str) -> str | None:
    """Reduce a path-like name to a safe basename; None if nothing usable remains."""
    base = re.split(r"[\\/]", name or "")[-1].strip()
    if not base or base in {".", ".."} or _CTRL.search(base):
        return None
    return base


def neutralize_csv_cell(value: object) -> str:
    """Prefix cells that spreadsheets would treat as formulas (CSV injection)."""
    text = "" if value is None else str(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def extension_of(filename: str) -> str:
    return filename.rsplit(".", 1)[-1].lower() if "." in filename else ""


def default_name(email: str) -> str:
    return email.split("@", 1)[0]
