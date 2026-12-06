"""Pictures pasted in the Claude chat composer (vaultnotes.claude_paste)."""

from __future__ import annotations

import base64
import os
import time
from datetime import datetime
from pathlib import Path

import pytest

from vaultnotes.claude_paste import (
    KEEP_DAYS,
    MAX_IMAGE_BYTES,
    PasteError,
    image_kind,
    is_pasted,
    prune,
    save_image,
)

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 32
WEBP = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 20


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


@pytest.mark.parametrize("data, kind", [(PNG, "png"), (JPEG, "jpg"), (b"GIF89a....", "gif"),
                                        (WEBP, "webp"), (b"<svg></svg>", None), (b"", None)])
def test_the_kind_comes_from_the_first_bytes(data: bytes, kind: str | None) -> None:
    assert image_kind(data) == kind


def test_a_data_url_is_saved_with_the_right_extension(tmp_path: Path) -> None:
    path = save_image(tmp_path, "data:image/png;base64," + b64(PNG), now=datetime(2026, 12, 6, 1, 30, 0))
    assert path.parent == tmp_path
    assert path.name.startswith("paste-20261206-013000-") and path.suffix == ".png"
    assert path.read_bytes() == PNG
    assert not list(tmp_path.glob("*.tmp"))


def test_plain_base64_works_and_names_do_not_collide(tmp_path: Path) -> None:
    now = datetime(2026, 12, 6, 1, 30, 0)
    first, second = save_image(tmp_path, b64(JPEG), now=now), save_image(tmp_path, b64(JPEG), now=now)
    assert first != second and first.suffix == ".jpg"


@pytest.mark.parametrize("data", [None, "", 42, "data:image/png,notbase64", "not base64 at all!",
                                  b64(b"<svg onload=alert(1)></svg>"), "data:text/html;base64," + b64(b"<b>x</b>")])
def test_anything_but_a_picture_is_refused(tmp_path: Path, data: object) -> None:
    with pytest.raises(PasteError):
        save_image(tmp_path, data)
    assert not any(tmp_path.iterdir())


def test_a_huge_picture_is_refused_before_decoding(tmp_path: Path) -> None:
    with pytest.raises(PasteError) as info:
        save_image(tmp_path, "A" * (MAX_IMAGE_BYTES * 4 // 3 + 100))
    assert info.value.code == "too_big"


def test_old_pictures_go_and_other_files_stay(tmp_path: Path) -> None:
    old = tmp_path / "paste-20261101-000000-00000000.png"
    new = tmp_path / "paste-20261205-000000-11111111.png"
    mine = tmp_path / "keep-me.png"
    for path in (old, new, mine):
        path.write_bytes(PNG)
    long_ago = time.time() - (KEEP_DAYS + 1) * 86400
    os.utime(old, (long_ago, long_ago))
    os.utime(mine, (long_ago, long_ago))
    assert prune(tmp_path) == 1
    assert not old.exists() and new.exists() and mine.exists()


def test_is_pasted_only_matches_our_own_files(tmp_path: Path) -> None:
    folder = tmp_path / "claude-paste"
    name = "paste-20261206-013000-1a2b3c4d.png"
    assert is_pasted(str(folder / name), folder)
    assert is_pasted(str(folder / name).replace("\\", "/"), folder)
    assert is_pasted(str(folder).upper() + "\\" + name, folder)  # Windows folders ignore case
    assert not is_pasted(str(folder / "sub" / name), folder)
    assert not is_pasted(str(folder / ".." / "claude-paste" / name), folder)
    assert not is_pasted(str(folder / "secrets.png"), folder)
    assert not is_pasted(str(folder / "paste-20261206-013000-1a2b3c4d.png.exe"), folder)
    assert not is_pasted(name, folder)  # relative
    assert not is_pasted(str(folder / name), None)
    assert not is_pasted(None, folder)
