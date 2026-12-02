import io
import zipfile

import pytest

from app.services.certificates import CertificateError, match_certificates, save_uploads
from app.services.csv_parser import (
    BAD_EXTENSION,
    EMPTY_FILE,
    MISSING_FILE,
    ParsedRow,
)

ALLOWED = {"pdf", "png", "jpg", "jpeg"}
MB = 1024 * 1024


def make_zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def save(tmp_path, uploads, max_entry=MB, max_total=10 * MB):
    return save_uploads(uploads, tmp_path / "up", ALLOWED, max_entry, max_total)


def test_loose_files_saved(tmp_path):
    store = save(tmp_path, [("A.pdf", b"x"), ("b.png", b"y")])
    assert set(store.files) == {"a.pdf", "b.png"}
    assert store.files["a.pdf"].read_bytes() == b"x"


def test_zip_slip_entries_stay_inside_destination(tmp_path):
    data = make_zip({"../../evil.pdf": b"x", "a/../../b.pdf": b"y", "/abs/c.pdf": b"z"})
    store = save(tmp_path, [("certs.zip", data)])
    dest = (tmp_path / "up").resolve()
    assert set(store.files) == {"evil.pdf", "b.pdf", "c.pdf"}
    for path in store.files.values():
        assert path.resolve().parent == dest
    assert not (tmp_path / "evil.pdf").exists()


def test_zip_skips_dirs_hidden_and_macosx(tmp_path):
    data = make_zip(
        {"folder/": b"", ".hidden.pdf": b"x", "__MACOSX/._a.pdf": b"x", "sub/ok.pdf": b"x"}
    )
    store = save(tmp_path, [("c.zip", data)])
    assert set(store.files) == {"ok.pdf"}


def test_zip_entry_over_size_limit_rejected(tmp_path):
    data = make_zip({"big.pdf": b"0" * 2000})
    with pytest.raises(CertificateError, match="size limit"):
        save(tmp_path, [("c.zip", data)], max_entry=1000)


def test_zip_bomb_total_limit(tmp_path):
    data = make_zip({f"f{i}.pdf": b"0" * 900 for i in range(10)})  # compresses tiny
    assert len(data) < 3000
    with pytest.raises(CertificateError, match="zip bomb"):
        save(tmp_path, [("c.zip", data)], max_entry=1000, max_total=5000)


def test_invalid_zip(tmp_path):
    with pytest.raises(CertificateError, match="not a valid zip"):
        save(tmp_path, [("c.zip", b"definitely not a zip")])


def test_loose_file_over_limit(tmp_path):
    with pytest.raises(CertificateError, match="per-file"):
        save(tmp_path, [("a.pdf", b"0" * 2000)], max_entry=1000)
    assert not (tmp_path / "up" / "a.pdf").exists()


def test_disallowed_extension_not_stored(tmp_path):
    store = save(tmp_path, [("run.exe", b"x"), ("ok.pdf", b"x")])
    assert set(store.files) == {"ok.pdf"}
    assert store.rejected == {"run.exe": BAD_EXTENSION}


def row(n, email, cert):
    return ParsedRow(n, email, email.split("@")[0], cert)


def test_matching_is_case_insensitive_and_reports_problems(tmp_path):
    store = save(tmp_path, [("Ayesha.PDF", b"x"), ("empty.pdf", b""), ("s.pdf", b"x")])
    rows = [
        row(2, "a@x.com", "ayesha.pdf"),
        row(3, "b@x.com", "missing.pdf"),
        row(4, "c@x.com", "malware.exe"),
        row(5, "d@x.com", "empty.pdf"),
        row(6, "e@x.com", "s.pdf"),
        row(7, "f@x.com", "S.PDF"),
    ]
    warnings = match_certificates(rows, store, ALLOWED)
    assert [r.reason for r in rows] == [None, MISSING_FILE, BAD_EXTENSION, EMPTY_FILE, None, None]
    assert warnings == 1  # s.pdf shared by two valid recipients, still valid


def test_invalid_rows_are_left_alone(tmp_path):
    store = save(tmp_path, [])
    bad = row(2, "a@x.com", "a.pdf")
    bad.mark_invalid("bad_email", "invalid email")
    match_certificates([bad], store, ALLOWED)
    assert bad.reason == "bad_email"
