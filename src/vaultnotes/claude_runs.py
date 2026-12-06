"""The History space: every finished Claude reply, kept so it can be evaluated later.

When a reply ends, the Dashboard (the Map space) has its final picture: who asked and
from where, how long it ran, what it cost, the tokens, how full the context got and
which agents worked.  :class:`RunLog` appends that picture to
``%LOCALAPPDATA%\\VaultNotes\\claude-runs.jsonl``, one JSON line per reply.

Like ``claude-map.json`` it holds no titles and no text, so it holds no PHI: chat
titles, agent descriptions and tool summaries may name a patient, so they are left
out.  The chat id is kept instead, and the page finds the title in the chat list
when it draws the row.  Only who asked and from where (a teammate's Slack name and
channel, from juno-watch), the project's name and tool names are kept as words.  The
file sits on this PC only and is never
backed up.  It keeps the newest :data:`MAX_RUNS` replies.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

#: Replies the file keeps (about a year of a busy day's worth; ~1 KB each).
MAX_RUNS = 5000
#: The file is cut back to MAX_RUNS once it grows this far past it (not on every write).
TRIM_SLACK = 500
#: The most rows one read hands the page.
MAX_READ = MAX_RUNS

_STATUSES = frozenset({"replied", "posted", "denied", "failed", "stopped"})


def _int(value: Any) -> int:
    return int(value) if isinstance(value, (int, float)) and value > 0 else 0


def _text(value: Any, limit: int) -> str:
    return value[:limit] if isinstance(value, str) else ""


def record(snapshot: dict[str, Any]) -> dict[str, Any]:
    """The part of a finished run's snapshot the log keeps: numbers and names, no titles or text."""
    origin = snapshot.get("origin") if isinstance(snapshot.get("origin"), dict) else {}
    via = "slack" if origin.get("via") == "slack" else "app"
    tokens = snapshot.get("tokens") if isinstance(snapshot.get("tokens"), dict) else {}
    context = snapshot.get("context") if isinstance(snapshot.get("context"), dict) else {}
    agents = snapshot.get("agents") if isinstance(snapshot.get("agents"), list) else []
    cost = snapshot.get("cost")
    return {
        "chat": _text(snapshot.get("chat"), 64),
        "project": _text(snapshot.get("project"), 80) or None,  # its name, as the Dashboard shows it
        "via": via,
        "who": _text(origin.get("who"), 60) if via == "slack" else "",
        "where": _text(origin.get("where"), 60) if via == "slack" else "",
        "status": snapshot.get("status") if snapshot.get("status") in _STATUSES else "failed",
        "started": _int(snapshot.get("started")),
        "ended": _int(snapshot.get("ended")),
        "ms": _int(snapshot.get("elapsed_ms")),
        "model": _text(snapshot.get("model"), 80) or None,
        "cost": round(float(cost), 4) if isinstance(cost, (int, float)) and cost > 0 else 0.0,
        "exact": snapshot.get("cost_exact") is True,
        "tokens": {k: _int(tokens.get(k)) for k in ("input", "output", "cache_read", "cache_write")},
        "context": {"used": _int(context.get("used")), "window": _int(context.get("window"))},
        "tools": _int(snapshot.get("tools")),
        "trail": [_text(n, 60) for n in (snapshot.get("trail") or []) if isinstance(n, str)][:8],
        # Kind (code-tracer, log-analyst...) and how it went; the description may name a patient.
        "agents": [{"kind": _text(a.get("kind"), 40), "ok": a.get("ok") is not False,
                    "ms": _int(a.get("ms")), "steps": _int(a.get("steps"))}
                   for a in agents if isinstance(a, dict)][:40],
    }


class RunLog:
    """Finished replies, appended one JSON line each.  ``path`` None keeps them in memory (tests)."""

    def __init__(self, path: Path | None = None, max_runs: int = MAX_RUNS) -> None:
        self.path = path
        self.max_runs = max_runs
        self._lock = threading.Lock()
        self._memory: list[dict[str, Any]] = []

    def add(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        row = record(snapshot)
        with self._lock:
            if self.path is None:
                self._memory = (self._memory + [row])[-self.max_runs:]
                return row
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(row) + "\n")
                self._trim()
            except OSError:
                pass  # the History is a nicety; never fail a reply over it
        return row

    def _trim(self) -> None:
        """Cut the file back to the newest ``max_runs`` lines once it is well past that (under the lock)."""
        lines = self.path.read_text(encoding="utf-8").splitlines()
        if len(lines) <= self.max_runs + TRIM_SLACK:
            return
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text("\n".join(lines[-self.max_runs:]) + "\n", encoding="utf-8")
        os.replace(tmp, self.path)

    def read(self, limit: int = MAX_READ) -> list[dict[str, Any]]:
        """The newest ``limit`` replies, newest first.  Damaged lines are skipped."""
        with self._lock:
            if self.path is None:
                rows = list(self._memory)
            else:
                try:
                    lines = self.path.read_text(encoding="utf-8").splitlines()
                except OSError:
                    return []
                rows = []
                for line in lines[-max(limit, 0):]:
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(row, dict) and isinstance(row.get("chat"), str):
                        rows.append(row)
        rows.reverse()
        return rows[:max(limit, 0)]
