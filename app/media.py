"""Uploaded photo storage in the ignored data folder, next to the database.

Files get random names, so a name reveals nothing and cannot be guessed. Every upload
is re-encoded (app.damage.normalise_upload) before it is stored, which also strips
metadata such as GPS location.
"""

from pathlib import Path
import re
import secrets

KINDS = ("vehicles", "inspections")
NAME = re.compile(r"[0-9a-f]{32}\.jpg")
MAX_UPLOAD_BYTES = 12 * 1024 * 1024


class UploadTooLarge(ValueError):
    pass


def folder(database: Path, kind: str) -> Path:
    if kind not in KINDS:
        raise ValueError("Unknown media kind")
    path = Path(database).parent / "uploads" / kind
    path.mkdir(parents=True, exist_ok=True)
    return path


def read_upload(upload) -> bytes:
    """Read a FastAPI UploadFile, refusing anything over the size limit."""
    if upload is None or not getattr(upload, "filename", ""):
        return b""
    data = upload.file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise UploadTooLarge("Photos must be 12 MB or smaller.")
    return data


def store(database: Path, kind: str, data: bytes) -> str:
    name = secrets.token_hex(16) + ".jpg"
    (folder(database, kind) / name).write_bytes(data)
    return name


def path_for(database: Path, kind: str, name: str) -> Path | None:
    if not NAME.fullmatch(name or ""):
        return None
    path = folder(database, kind) / name
    return path if path.is_file() else None


def read(database: Path, kind: str, name: str) -> bytes:
    path = path_for(database, kind, name)
    if path is None:
        raise FileNotFoundError(name)
    return path.read_bytes()


def remove(database: Path, kind: str, names) -> None:
    for name in names:
        path = path_for(database, kind, name)
        if path:
            path.unlink(missing_ok=True)
