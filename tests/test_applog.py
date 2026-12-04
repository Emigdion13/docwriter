"""The app log: evidence after a crash, without leaking what the user wrote."""
from __future__ import annotations

import logging
import sys
import threading
from pathlib import Path

import pytest

from vaultnotes import applog


@pytest.fixture()
def fresh_log():
    """Each test installs into its own folder; undo the global hooks afterwards."""
    old_handlers = list(applog.log.handlers)
    old_hook, old_thread_hook = sys.excepthook, threading.excepthook
    for h in old_handlers:
        applog.log.removeHandler(h)
    yield
    for h in list(applog.log.handlers):
        applog.log.removeHandler(h)
        h.close()
    for h in old_handlers:
        applog.log.addHandler(h)
    sys.excepthook, threading.excepthook = old_hook, old_thread_hook
    import faulthandler
    faulthandler.disable()


def read(path: Path) -> str:
    for h in applog.log.handlers:
        h.flush()
    return path.read_text(encoding="utf-8")


def test_install_writes_a_start_line_and_only_once(tmp_path: Path, fresh_log) -> None:
    applog.install(tmp_path)
    applog.install(tmp_path)  # a second call adds nothing
    assert len([h for h in applog.log.handlers if getattr(h, "_vaultnotes", False)]) == 1
    text = read(tmp_path / applog.LOG_NAME)
    assert text.count("VaultNotes started") == 1
    assert (tmp_path / applog.CRASH_NAME).exists()


def test_uncaught_thread_error_is_logged_without_its_message(tmp_path: Path, fresh_log) -> None:
    applog.install(tmp_path)

    def boom() -> None:
        raise ValueError("patient Jane Doe MRN 12345")  # what a message could quote

    t = threading.Thread(target=boom, name="worker-1")
    t.start()
    t.join()
    text = read(tmp_path / applog.LOG_NAME)
    assert "Uncaught ValueError in thread worker-1" in text
    assert "test_applog.py" in text and "in boom" in text
    assert "Jane" not in text and "12345" not in text


def test_a_folder_that_cannot_be_written_does_not_break_the_app(tmp_path: Path, fresh_log) -> None:
    missing = tmp_path / "no" / "such" / "folder"
    assert applog.install(missing) is applog.log  # quietly no log
    assert not any(getattr(h, "_vaultnotes", False) for h in applog.log.handlers)


def test_frames_have_no_source_text() -> None:
    try:
        secret = "do not log me"  # noqa: F841
        raise RuntimeError(secret)
    except RuntimeError:
        tb = sys.exc_info()[2]
    out = applog.frames(tb)
    assert "test_applog.py:" in out and "do not log me" not in out
    logging.getLogger("vaultnotes")  # same logger the app uses
