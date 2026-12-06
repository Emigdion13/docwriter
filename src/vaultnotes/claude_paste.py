"""Pictures pasted into the Claude chat composer.

A chat message goes to Claude Code as plain text, so a pasted picture is saved
as a file and the message names it::

    [Image: C:\\Users\\me\\AppData\\Local\\VaultNotes\\claude-paste\\paste-20261206-013000-1a2b3c4d.png]

Claude opens it with its Read tool, which shows it the picture.  VaultNotes
allows those reads without a pop-up, for files saved here and nothing else
(:func:`is_pasted`).

The folder is ``%LOCALAPPDATA%\\VaultNotes\\claude-paste``: on this PC only and
never backed up, because a screenshot may hold PHI.  Pictures older than
:data:`KEEP_DAYS` are removed whenever a new one is saved.
"""

from __future__ import annotations

import base64
import binascii
import os
import re
import secrets
import time
from datetime import datetime
from pathlib import Path, PurePath
from typing import Any

#: Bigger pictures are refused (a full-screen PNG is a few MB).
MAX_IMAGE_BYTES = 10 * 1024 * 1024
#: Pasted pictures are kept this long, then removed.
KEEP_DAYS = 14

NAME_RE = re.compile(r"^paste-\d{8}-\d{6}-[0-9a-f]{8}\.(png|jpg|gif|webp)$")


class PasteError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def default_paste_root() -> Path:
    """``%LOCALAPPDATA%\\VaultNotes\\claude-paste``: on this PC only, never backed up."""
    base = os.environ.get("LOCALAPPDATA")
    return (Path(base) if base else Path.home() / ".vaultnotes") / "VaultNotes" / "claude-paste"


def image_kind(data: bytes) -> str | None:
    """The file extension for a PNG, JPEG, GIF or WebP picture, from its first bytes."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def decode(data: Any) -> bytes:
    """The picture's bytes from base64, with or without a ``data:image/...;base64,`` start."""
    if not isinstance(data, str) or not data:
        raise PasteError("invalid_input", "That is not a picture.")
    if data.startswith("data:"):
        head, _, data = data.partition(",")
        if not head.endswith(";base64"):
            raise PasteError("invalid_input", "That is not a picture.")
    if len(data) * 3 // 4 > MAX_IMAGE_BYTES + 3:
        raise PasteError("too_big", f"That picture is over {MAX_IMAGE_BYTES // (1024 * 1024)} MB.")
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise PasteError("invalid_input", "That is not a picture.") from exc
    if len(raw) > MAX_IMAGE_BYTES:
        raise PasteError("too_big", f"That picture is over {MAX_IMAGE_BYTES // (1024 * 1024)} MB.")
    return raw


def prune(folder: Path, now: float | None = None) -> int:
    """Remove pasted pictures older than :data:`KEEP_DAYS`; returns how many went."""
    cutoff = (now if now is not None else time.time()) - KEEP_DAYS * 86400
    removed = 0
    try:
        files = list(folder.iterdir())
    except OSError:
        return 0
    for path in files:
        try:
            if NAME_RE.match(path.name) and path.stat().st_mtime < cutoff:
                path.unlink()
                removed += 1
        except OSError:
            pass
    return removed


def save_image(folder: Path, data: Any, now: datetime | None = None) -> Path:
    """Save a pasted picture (base64) in ``folder``; returns its path."""
    raw = decode(data)
    kind = image_kind(raw)
    if kind is None:
        raise PasteError("invalid_input", "Only PNG, JPEG, GIF and WebP pictures can be pasted.")
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise PasteError("write_failed", "The picture could not be saved.") from exc
    prune(folder)
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    path = folder / f"paste-{stamp}-{secrets.token_hex(4)}.{kind}"
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_bytes(raw)
        os.replace(tmp, path)
    except OSError as exc:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise PasteError("write_failed", "The picture could not be saved.") from exc
    return path


def is_pasted(path: Any, folder: Path | None) -> bool:
    """Whether ``path`` is a picture saved by :func:`save_image` in ``folder``.

    Strict on purpose: an absolute path, right inside the folder (no sub
    folders, no ``..``), named the way :func:`save_image` names files.
    """
    if folder is None or not isinstance(path, str) or not path.strip():
        return False
    pure = PurePath(path)
    if not pure.is_absolute() or any(part in (".", "..") for part in pure.parts):
        return False
    if not NAME_RE.match(pure.name):
        return False
    parent = pure.parent.as_posix().casefold().rstrip("/")
    return parent == PurePath(folder).as_posix().casefold().rstrip("/")
