import pytest

from app.services.csv_parser import (
    BAD_EMAIL,
    DUPLICATE,
    EMPTY_CERT,
    HEADER_INJECTION,
    CsvError,
    parse_csv,
)


def csv_bytes(text: str, bom: bool = False) -> bytes:
    return (("﻿" if bom else "") + text).encode("utf-8")


def test_basic_rows_and_name_fallback():
    rows = parse_csv(csv_bytes("email,certificate,name\na@x.com,a.pdf,Ayesha\nb@x.com,b.pdf,\n"))
    assert [(r.email, r.name, r.valid) for r in rows] == [
        ("a@x.com", "Ayesha", True),
        ("b@x.com", "b", True),
    ]


def test_bom_and_header_case_and_spaces():
    rows = parse_csv(csv_bytes(" Email , CERTIFICATE ,Name\na@x.com,a.pdf,A\n", bom=True))
    assert len(rows) == 1 and rows[0].valid


def test_name_column_optional():
    rows = parse_csv(csv_bytes("email,certificate\njo@x.com,j.pdf\n"))
    assert rows[0].name == "jo"


@pytest.mark.parametrize("text", ["email,name\na@x.com,A\n", "certificate\na.pdf\n"])
def test_missing_required_column(text):
    with pytest.raises(CsvError, match="missing required"):
        parse_csv(csv_bytes(text))


def test_empty_and_non_utf8():
    with pytest.raises(CsvError, match="empty"):
        parse_csv(b"\n\n  \n")
    with pytest.raises(CsvError, match="UTF-8"):
        parse_csv(b"email,certificate\n\xff\xfe,a.pdf\n")


def test_blank_lines_skipped_and_row_numbers_follow_file_lines():
    rows = parse_csv(csv_bytes("email,certificate\n\na@x.com,a.pdf\n\n\nb@x.com,b.pdf\n"))
    assert [r.row_number for r in rows] == [3, 6]


def test_duplicates_first_wins_case_insensitive():
    rows = parse_csv(csv_bytes("email,certificate\na@x.com,a.pdf\nA@X.com,b.pdf\n"))
    assert rows[0].valid
    assert rows[1].reason == DUPLICATE and rows[1].error == "duplicate of row 2"


def test_bad_email_and_empty_certificate():
    rows = parse_csv(csv_bytes("email,certificate\nnot-an-email,a.pdf\nok@x.com,\n"))
    assert rows[0].reason == BAD_EMAIL
    assert rows[1].reason == EMPTY_CERT


def test_header_injection_in_quoted_fields():
    rows = parse_csv(csv_bytes('email,certificate,name\na@x.com,a.pdf,"Eve\nBcc: evil@x.com"\n'))
    assert rows[0].reason == HEADER_INJECTION and not rows[0].valid


def test_short_row_does_not_crash():
    rows = parse_csv(csv_bytes("email,certificate,name\na@x.com\n"))
    assert rows[0].reason == EMPTY_CERT
