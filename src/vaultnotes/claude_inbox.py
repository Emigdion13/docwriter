"""Requests other tools on this PC drop in for the Claude space.

A tool such as ``tools\\juno-watch`` (Slack messages that ask Juno for help)
writes one JSON file per request into ``%LOCALAPPDATA%\\VaultNotes\\claude-inbox``::

    {"project": "Support", "text": "the first message of the new chat",
     "context": "optional: instructions for that chat, kept out of the chat window",
     "thread": "optional: a key for the conversation, e.g. the Slack thread"}

``text`` is what the chat shows as its first message.  ``context`` goes into
that chat's system prompt on every turn instead, so ids and standing rules
don't clutter the window.  Requests with the same ``thread`` go to the same
chat: a follow-up in a Slack thread continues the chat that thread started.

While the app runs, :class:`InboxWatcher` looks at the folder every few seconds
and hands each request to ``deliver``, which starts a new chat in that project
(or continues the thread's chat).
A delivered file is deleted.  A request that cannot run yet (the Claude space is
off, too many replies running) stays for the next look.  A follow-up whose chat
is still replying (:class:`InboxBusy`) waits too, but only it and later requests
of the same thread wait: the others go ahead.  A damaged or refused file moves
to ``bad\\`` so it is not tried forever.

The folder sits next to ``claude-queue`` on this PC only and is never backed up:
a request may hold what the Slack message held.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Callable

#: Seconds between looks at the folder.
INBOX_POLL_SECONDS = 15.0
#: A request file bigger than this is refused (the chat prompt limit is 100 000 characters).
MAX_REQUEST_BYTES = 200_000
#: Project names are short; anything longer is a damaged file.
MAX_PROJECT_NAME = 80
#: Thread keys are short ids (``C0123:1796145180.024179``); anything longer is a damaged file.
MAX_THREAD_KEY = 120


class InboxRetry(Exception):
    """The request cannot start now; leave it for the next look."""


class InboxBusy(InboxRetry):
    """The thread's chat is still replying: this request (and its thread) waits, the rest go on."""


class InboxReject(Exception):
    """The request can never start; move it out of the way."""


def default_inbox_root() -> Path:
    """``%LOCALAPPDATA%\\VaultNotes\\claude-inbox``: on this PC only, never backed up."""
    base = os.environ.get("LOCALAPPDATA")
    return (Path(base) if base else Path.home() / ".vaultnotes") / "VaultNotes" / "claude-inbox"


def pending(folder: Path) -> list[Path]:
    """Request files waiting, oldest name first (writers name them by time)."""
    try:
        return sorted(p for p in folder.glob("*.json") if p.is_file())
    except OSError:
        return []


def read_request(path: Path) -> tuple[str, str, str, str] | None:
    """``(project, text, context, thread)`` from a request file, or None when it is damaged."""
    try:
        if path.stat().st_size > MAX_REQUEST_BYTES:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    project, text = data.get("project"), data.get("text")
    if not isinstance(project, str) or not project.strip() or len(project) > MAX_PROJECT_NAME:
        return None
    if not isinstance(text, str) or not text.strip():
        return None
    context = data.get("context", "")
    if not isinstance(context, str):
        return None
    thread = data.get("thread", "")
    if not isinstance(thread, str) or len(thread) > MAX_THREAD_KEY:
        return None
    return project.strip(), text, context.strip(), thread.strip()


def _set_aside(path: Path) -> None:
    bad = path.parent / "bad"
    try:
        bad.mkdir(exist_ok=True)
        os.replace(path, bad / path.name)
    except OSError:
        try:
            path.unlink()
        except OSError:
            pass


class InboxWatcher:
    """Hands each request in ``folder`` to ``deliver(project, text, context, thread)``."""

    def __init__(
        self,
        folder: Path,
        deliver: Callable[[str, str, str, str], object],
        interval: float = INBOX_POLL_SECONDS,
    ) -> None:
        self.folder = folder
        self._deliver = deliver
        self.interval = interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def poll_once(self) -> int:
        """Deliver what is waiting; returns how many requests started."""
        started = 0
        waiting: set[str] = set()  # threads whose chat is busy: their later requests wait too
        for path in pending(self.folder):
            request = read_request(path)
            if request is None:
                _set_aside(path)
                continue
            thread = request[3]
            if thread and thread in waiting:
                continue
            try:
                self._deliver(*request)
            except InboxBusy:
                if thread:
                    waiting.add(thread)
                    continue
                break
            except InboxRetry:
                break  # keep the order: the rest wait behind this one
            except InboxReject:
                _set_aside(path)
                continue
            try:
                path.unlink()
            except OSError:
                pass
            started += 1
        return started

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                self.poll_once()
            except Exception:  # noqa: BLE001 - the watcher must outlive one bad look
                pass

    def start(self) -> None:
        if self._thread is not None:
            return
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        self._thread = threading.Thread(target=self._run, name="VaultNotes-claude-inbox", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
