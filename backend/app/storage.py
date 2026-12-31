"""Where attachments are kept. A directory for now (a volume every replica mounts); an object store is another class
with these three methods, chosen in `store`."""
from __future__ import annotations

import hashlib
import os
import re
import uuid
from pathlib import Path
from typing import BinaryIO, Protocol

from app.config import settings


class TooLarge(Exception):
    pass


class Store(Protocol):
    def save(self, source: BinaryIO, limit: int) -> tuple[str, int, str, bytes]: ...
    def path(self, key: str) -> Path: ...
    def remove(self, key: str) -> None: ...


class DirectoryStore:
    def __init__(self, root: str):
        self.root = Path(root)

    def save(self, source: BinaryIO, limit: int) -> tuple[str, int, str, bytes]:
        """(key, size, sha256, the first bytes). Written aside and renamed: a file is whole or not there."""
        key = uuid.uuid4().hex
        final = self.path(key)
        final.parent.mkdir(parents=True, exist_ok=True)
        part = final.with_suffix(".part")
        digest, size, head = hashlib.sha256(), 0, b""
        try:
            with open(part, "xb") as out:
                while chunk := source.read(1 << 20):
                    size += len(chunk)
                    if size > limit:
                        raise TooLarge()
                    head = head or chunk[:4096]
                    digest.update(chunk)
                    out.write(chunk)
                out.flush()
                os.fsync(out.fileno())
            os.replace(part, final)
        finally:
            part.unlink(missing_ok=True)
        return key, size, digest.hexdigest(), head

    def path(self, key: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{32}", key):
            raise ValueError("not a storage key")
        return self.root / key[:2] / key

    def remove(self, key: str) -> None:
        self.path(key).unlink(missing_ok=True)


store: Store = DirectoryStore(settings.attachments_dir)

_MAGIC = ((b"\x89PNG\r\n\x1a\n", "image/png"), (b"\xff\xd8\xff", "image/jpeg"), (b"GIF87a", "image/gif"), (b"GIF89a", "image/gif"),
          (b"%PDF-", "application/pdf"))


def media_type(head: bytes) -> str:
    """What the bytes are, whatever the client calls them. Only pictures, PDF and plain text are named: anything else,
    HTML and SVG above all, is for downloading and never for a browser to open."""
    for magic, name in _MAGIC:
        if head.startswith(magic):
            return name
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    try:
        text = head.decode("utf-8", errors="strict") if len(head) < 4096 else head[:-4].decode("utf-8", errors="ignore")
    except UnicodeDecodeError:
        return "application/octet-stream"
    if head and "\x00" not in text and "�" not in text and not re.search(r"<\s*(!doctype|html|svg|script|\?xml)", text, re.I):
        return "text/plain"
    return "application/octet-stream"


def clean_name(raw: str) -> str:
    """The name without a path, control characters or what would turn the text around it."""
    name = re.split(r"[\\/]", raw or "")[-1]
    name = re.sub(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]", "", name).strip().strip(".")
    if len(name) > 150:
        stem, dot, ext = name.rpartition(".")
        name = f"{stem[:150 - len(ext) - 1]}.{ext}" if dot and len(ext) < 12 else name[:150]
    return name or "file"
