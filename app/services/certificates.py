"""Save certificate uploads, unzip safely, and match files to CSV rows."""

import io
import shutil
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO

from app.services.csv_parser import BAD_EXTENSION, EMPTY_FILE, MISSING_FILE, ParsedRow
from app.services.validators import extension_of, safe_basename


class CertificateError(ValueError):
    """Upload rejected as a whole (zip bomb, oversized entry, corrupt zip)."""


@dataclass
class CertificateStore:
    """Files available to a campaign, keyed by lower-cased basename."""

    files: dict[str, Path] = field(default_factory=dict)
    rejected: dict[str, str] = field(default_factory=dict)  # lower name -> reason key

    def add(
        self, name: str, stream: BinaryIO, dest: Path, allowed: set[str], max_entry: int
    ) -> int:
        """Write one file; returns bytes written (0 if skipped). Enforces max_entry."""
        base = safe_basename(name)
        if base is None or base.startswith("."):
            return 0
        key = base.lower()
        if key in self.files or key in self.rejected:
            return 0  # first one wins
        if extension_of(base) not in allowed:
            self.rejected[key] = BAD_EXTENSION
            return 0
        dest.mkdir(parents=True, exist_ok=True)
        target = dest / base
        written = 0
        with open(target, "wb") as out:
            while chunk := stream.read(64 * 1024):
                written += len(chunk)
                if written > max_entry:
                    out.close()
                    target.unlink(missing_ok=True)
                    raise CertificateError(f"{base} exceeds the per-file size limit")
                out.write(chunk)
        self.files[key] = target
        return written


def save_uploads(
    uploads: list[tuple[str, bytes]],
    dest: Path,
    allowed: set[str],
    max_entry: int,
    max_total: int,
) -> CertificateStore:
    """Save loose files and/or .zip archives. Zips are expanded with safety limits."""
    store = CertificateStore()
    total = 0
    for name, data in uploads:
        if (safe_basename(name) or "").lower().endswith(".zip"):
            total += _extract_zip(store, data, dest, allowed, max_entry, max_total - total)
        else:
            total += store.add(name, io.BytesIO(data), dest, allowed, max_entry)
        if total > max_total:
            raise CertificateError("total certificate size exceeds the limit")
    return store


def _extract_zip(
    store: CertificateStore,
    data: bytes,
    dest: Path,
    allowed: set[str],
    max_entry: int,
    budget: int,
) -> int:
    total = 0
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise CertificateError("uploaded file is not a valid zip archive") from exc
    with zf:
        for info in zf.infolist():
            if info.is_dir() or info.filename.startswith("__MACOSX/"):
                continue
            if info.file_size > max_entry:  # declared size; re-checked while copying
                raise CertificateError(f"{safe_basename(info.filename)} exceeds the size limit")
            with zf.open(info) as src:
                total += store.add(info.filename, src, dest, allowed, max_entry)
            if total > budget:
                raise CertificateError("extracted size exceeds the limit (possible zip bomb)")
    return total


def remove_store(dest: Path) -> None:
    shutil.rmtree(dest, ignore_errors=True)


def match_certificates(rows: list[ParsedRow], store: CertificateStore, allowed: set[str]) -> int:
    """Mark rows with a missing or unusable certificate invalid.

    Returns the warning count: certificate files shared by more than one valid recipient.
    """
    for row in rows:
        if not row.valid:
            continue
        key = row.certificate.lower()
        if extension_of(key) not in allowed:
            row.mark_invalid(BAD_EXTENSION, f"file type not allowed: {row.certificate}")
        elif key in store.files:
            if store.files[key].stat().st_size == 0:
                row.mark_invalid(EMPTY_FILE, f"certificate file is empty: {row.certificate}")
        else:
            row.mark_invalid(MISSING_FILE, f"certificate file not found: {row.certificate}")
    uses = Counter(r.certificate.lower() for r in rows if r.valid)
    return sum(1 for n in uses.values() if n > 1)
