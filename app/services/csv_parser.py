"""Parse and validate the recipients CSV. Pure functions; no DB access."""

import csv
import io
from dataclasses import dataclass

from app.services.validators import check_header_safe, default_name, normalize_email

REQUIRED = ("email", "certificate")

# Reason keys used for per-reason counts in the validation summary.
BAD_EMAIL = "bad_email"
DUPLICATE = "duplicate"
EMPTY_CERT = "empty_certificate"
HEADER_INJECTION = "header_injection"
MISSING_FILE = "missing_file"
BAD_EXTENSION = "bad_extension"
EMPTY_FILE = "empty_file"


class CsvError(ValueError):
    """The file as a whole cannot be used (bad encoding, missing columns, empty)."""


@dataclass
class ParsedRow:
    row_number: int
    email: str
    name: str
    certificate: str
    error: str | None = None
    reason: str | None = None

    @property
    def valid(self) -> bool:
        return self.error is None

    def mark_invalid(self, reason: str, error: str) -> None:
        if self.error is None:  # first problem wins
            self.reason, self.error = reason, error


def parse_csv(data: bytes) -> list[ParsedRow]:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise CsvError("CSV must be UTF-8 encoded") from exc

    reader = csv.reader(io.StringIO(text, newline=""))
    header: list[str] | None = None
    for raw in reader:
        if any(cell.strip() for cell in raw):
            header = [c.strip().lower() for c in raw]
            break
    if header is None:
        raise CsvError("CSV is empty")
    missing = [c for c in REQUIRED if c not in header]
    if missing:
        raise CsvError(f"CSV is missing required column(s): {', '.join(missing)}")

    idx = {name: header.index(name) for name in (*REQUIRED, "name") if name in header}

    def cell(raw: list[str], col: str) -> str:
        i = idx.get(col)
        return raw[i].strip() if i is not None and i < len(raw) else ""

    rows: list[ParsedRow] = []
    seen: dict[str, int] = {}
    for raw in reader:
        if not any(c.strip() for c in raw):
            continue  # blank line
        row_number = reader.line_num
        raw_email = cell(raw, "email")
        certificate = cell(raw, "certificate")
        name = cell(raw, "name")
        row = ParsedRow(row_number, raw_email, name, certificate)

        for field, value in (("email", raw_email), ("name", name), ("certificate", certificate)):
            if msg := check_header_safe(value, field):
                row.mark_invalid(HEADER_INJECTION, msg)

        if row.valid:
            email, err = normalize_email(raw_email)
            if err or email is None:
                row.mark_invalid(BAD_EMAIL, err or "invalid email")
            else:
                row.email = email
                if email in seen:
                    row.mark_invalid(DUPLICATE, f"duplicate of row {seen[email]}")
                else:
                    seen[email] = row_number
        if row.valid and not certificate:
            row.mark_invalid(EMPTY_CERT, "certificate file name is empty")
        if row.valid and not name:
            row.name = default_name(row.email)
        rows.append(row)
    return rows
