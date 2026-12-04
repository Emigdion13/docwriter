"""A small app log, so a crash or a hang leaves evidence.

Until 2026-12-04 VaultNotes wrote no log of its own: when the Claude chat
"crashed while asking for approval" there was nothing to look at afterwards.

Two files in the app folder (``%APPDATA%\\VaultNotes``):

* ``app.log``: one line per event worth knowing (app start and close, a Claude
  process starting or ending with its exit code, an uncaught exception in any
  thread).  Rotated at 1 MB, 3 old copies kept.
* ``crash.log``: Python's :mod:`faulthandler` writes every thread's stack here
  when the interpreter itself dies (an access violation in a native library,
  for example), which no ``except`` can catch.

PHI and privacy: only exception *types* and stack frames (file name, line,
function) are logged, never exception messages, note text, prompts, tool input
or paths from the user's data.  Messages can quote any of those.
"""
from __future__ import annotations

import faulthandler
import logging
import os
import sys
import threading
import traceback
from logging.handlers import RotatingFileHandler
from pathlib import Path
from types import TracebackType
from typing import Any

LOG_NAME = "app.log"
CRASH_NAME = "crash.log"
MAX_BYTES = 1_000_000
BACKUPS = 3

log = logging.getLogger("vaultnotes")
_crash_file: Any = None


def frames(tb: TracebackType | None) -> str:
    """The stack as ``file:line in function`` lines: no source text, no message."""
    return "".join(f"  {Path(f.filename).name}:{f.lineno} in {f.name}\n" for f in traceback.extract_tb(tb))


def install(app_dir: Path | str) -> logging.Logger:
    """Start logging to ``app.log`` / ``crash.log`` in ``app_dir``; calling it again does nothing."""
    global _crash_file
    if any(getattr(h, "_vaultnotes", False) for h in log.handlers):
        return log
    app_dir = Path(app_dir)
    try:
        handler = RotatingFileHandler(app_dir / LOG_NAME, maxBytes=MAX_BYTES, backupCount=BACKUPS, encoding="utf-8")
    except OSError:
        return log  # no log is better than no app
    handler._vaultnotes = True  # type: ignore[attr-defined]
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s [%(threadName)s] %(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    log.propagate = False

    previous_hook = sys.excepthook

    def excepthook(kind: type[BaseException], value: BaseException, tb: TracebackType | None) -> None:
        log.error("Uncaught %s\n%s", kind.__name__, frames(tb))
        previous_hook(kind, value, tb)

    def thread_hook(args: threading.ExceptHookArgs) -> None:
        name = args.thread.name if args.thread is not None else "?"
        log.error("Uncaught %s in thread %s\n%s", args.exc_type.__name__, name, frames(args.exc_traceback))

    sys.excepthook = excepthook
    threading.excepthook = thread_hook
    try:
        _crash_file = open(app_dir / CRASH_NAME, "a", encoding="utf-8")  # noqa: SIM115 - kept open on purpose
        faulthandler.enable(_crash_file, all_threads=True)
    except (OSError, ValueError, RuntimeError):
        _crash_file = None
    log.info("VaultNotes started (pid %s, built app: %s)", os.getpid(), bool(getattr(sys, "frozen", False)))
    return log
