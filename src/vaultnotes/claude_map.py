"""What the Map space draws: each running Claude reply, live.

:class:`LiveRun` reads the same ``stream-json`` lines the chat reads (including
the sub-agents' own lines, which the chat skips) and keeps a small picture of
the run: who asked and from where, how long it has run, what it costs so far,
how full its context is, and which agents are working on what.

Claude Code only says the exact cost when a reply ends.  Until then the cost is
an estimate: each message's token usage times a rate per model.  The rate is
learned from the exact cost of every finished reply (``modelUsage.costUSD``)
and kept in :class:`Book`, so the estimate gets close after one reply per model.

:class:`Book` also keeps today's totals.  It holds numbers only, never titles or
text, so its file (``%LOCALAPPDATA%\\VaultNotes\\claude-map.json``) holds no PHI.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from datetime import date
from pathlib import Path
from typing import Any, Callable

#: What a token costs next to an uncached input token (Anthropic list price ratios).
WEIGHTS = {"input": 1.0, "cache_read": 0.1, "cache_5m": 1.25, "cache_1h": 2.0, "output": 5.0}
#: USD per weighted token before any reply taught us better.  Measured on
#: claude-sonnet-5-5 (Vertex, list cost basis) on 2026-12-05: $2 per million.
DEFAULT_RATE = 2e-6
#: Context window before a finished reply told us the real one.
DEFAULT_WINDOW = 200_000
#: Tool names that start a sub-agent.
AGENT_TOOLS = ("Agent", "Task")
#: How many recent tool names the run remembers for its trail.
TRAIL = 8
#: Finished runs the Map lists under "Recent" (memory only: titles may hold PHI).
RECENT = 12
#: Task statuses after which an agent or background command no longer runs (as claude_chat).
TASK_ENDED = frozenset({"completed", "failed", "killed", "stopped", "cancelled", "canceled", "error"})

_FROM_RE = re.compile(r"^From:\s*(.+?)(?:\s*\([A-Z0-9]+\))?\s*$", re.M)
_CHANNEL_RE = re.compile(r"^Channel:\s*(.+?)(?:\s*\([A-Z0-9]+\))?\s*$", re.M)
_JUNO_RE = re.compile(r"Juno · (.+?) in (#\S+|Slack)[ \t]*(?:\n|$)")


def _num(value: Any) -> int:
    return int(value) if isinstance(value, (int, float)) and value > 0 else 0


def weighted(usage: Any) -> float:
    """One API message's ``usage`` as uncached-input-token equivalents."""
    if not isinstance(usage, dict):
        return 0.0
    split = usage.get("cache_creation") if isinstance(usage.get("cache_creation"), dict) else {}
    one_hour = _num(split.get("ephemeral_1h_input_tokens"))
    five_min = max(_num(usage.get("cache_creation_input_tokens")) - one_hour, 0)
    return (_num(usage.get("input_tokens")) * WEIGHTS["input"]
            + _num(usage.get("cache_read_input_tokens")) * WEIGHTS["cache_read"]
            + five_min * WEIGHTS["cache_5m"] + one_hour * WEIGHTS["cache_1h"]
            + _num(usage.get("output_tokens")) * WEIGHTS["output"])


def weighted_model_usage(entry: Any) -> float:
    """A result line's ``modelUsage[model]`` (camelCase) as weighted tokens."""
    if not isinstance(entry, dict):
        return 0.0
    one_hour = _num(entry.get("cacheCreationEphemeral1hInputTokens"))
    five_min = max(_num(entry.get("cacheCreationInputTokens")) - one_hour, 0)
    return (_num(entry.get("inputTokens")) * WEIGHTS["input"]
            + _num(entry.get("cacheReadInputTokens")) * WEIGHTS["cache_read"]
            + five_min * WEIGHTS["cache_5m"] + one_hour * WEIGHTS["cache_1h"]
            + _num(entry.get("outputTokens")) * WEIGHTS["output"])


def context_tokens(usage: Any) -> int:
    """How much of the context window one main-thread message filled."""
    if not isinstance(usage, dict):
        return 0
    return (_num(usage.get("input_tokens")) + _num(usage.get("cache_read_input_tokens"))
            + _num(usage.get("cache_creation_input_tokens")))


def origin_of(text: Any) -> dict[str, str]:
    """Who asked and from where, from the turn's message.

    juno-watch starts its requests with ``Juno · Name in #channel`` (older ones
    had ``From: Name (U123)`` and ``Channel: #name (C123)`` lines); anything
    else was typed in the app.
    """
    if isinstance(text, str):
        juno = _JUNO_RE.match(text)
        if juno:
            return {"who": juno.group(1)[:60], "where": juno.group(2)[:60], "via": "slack"}
        asker, channel = _FROM_RE.search(text), _CHANNEL_RE.search(text)
        if asker and channel:
            return {"who": asker.group(1)[:60], "where": channel.group(1)[:60], "via": "slack"}
    return {"who": "You", "where": "VaultNotes chat", "via": "app"}


def _summary(name: str, tool_input: Any) -> str:
    # Imported late: claude_chat imports this module.
    from vaultnotes.claude_chat import summarize_tool
    return summarize_tool(name, tool_input)


class Book:
    """Rates and context windows learned per model, and today's totals.

    ``path`` None keeps everything in memory (tests); the app passes the file.
    """

    def __init__(self, path: Path | None = None, today: Callable[[], str] = lambda: date.today().isoformat()):
        self.path = path
        self._today = today
        self._lock = threading.Lock()
        self.rates: dict[str, float] = {}
        self.windows: dict[str, int] = {}
        self.day = {"date": today(), "runs": 0, "cost": 0.0, "ms": 0}
        self._load()

    def _load(self) -> None:
        if self.path is None:
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        for key, target, kind in (("rates", self.rates, float), ("windows", self.windows, int)):
            for model, value in (data.get(key) or {}).items():
                if isinstance(model, str) and isinstance(value, (int, float)) and value > 0:
                    target[model[:80]] = kind(value)
        day = data.get("day")
        if isinstance(day, dict) and day.get("date") == self._today():
            self.day = {"date": day["date"], "runs": _num(day.get("runs")),
                        "cost": float(day.get("cost") or 0) if isinstance(day.get("cost"), (int, float)) else 0.0,
                        "ms": _num(day.get("ms"))}

    def _save(self) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"rates": self.rates, "windows": self.windows, "day": self.day}),
                           encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            pass  # the Map is a nicety; never fail a reply over it

    def rate(self, model: str | None) -> float:
        with self._lock:
            return self.rates.get(model or "", DEFAULT_RATE)

    def window(self, model: str | None) -> int:
        with self._lock:
            return self.windows.get(model or "", DEFAULT_WINDOW)

    def learn(self, model_usage: Any) -> None:
        """Learn each model's rate and window from a finished reply's ``modelUsage``."""
        if not isinstance(model_usage, dict):
            return
        with self._lock:
            for model, entry in model_usage.items():
                if not isinstance(model, str) or not isinstance(entry, dict):
                    continue
                cost, tokens = entry.get("costUSD"), weighted_model_usage(entry)
                # Small replies round badly; only learn from ones worth a cent.
                if isinstance(cost, (int, float)) and cost >= 0.01 and tokens > 0:
                    self.rates[model[:80]] = cost / tokens
                if _num(entry.get("contextWindow")):
                    self.windows[model[:80]] = _num(entry.get("contextWindow"))

    def add_run(self, cost: float | None, ms: int) -> None:
        with self._lock:
            if self.day["date"] != self._today():
                self.day = {"date": self._today(), "runs": 0, "cost": 0.0, "ms": 0}
            self.day["runs"] += 1
            self.day["cost"] += cost or 0.0
            self.day["ms"] += max(ms, 0)
            self._save()

    def today(self) -> dict[str, Any]:
        with self._lock:
            if self.day["date"] != self._today():
                return {"date": self._today(), "runs": 0, "cost": 0.0, "ms": 0}
            return dict(self.day)


class LiveRun:
    """One reply, as the Map draws it.  Fed raw ``stream-json`` objects."""

    def __init__(
        self, chat_id: str, title: str, project: str | None, text: Any, book: Book,
        clock: Callable[[], float] = time.time, cost_base: float = 0.0,
    ) -> None:
        #: The process's total cost when this run began: ``total_cost_usd`` adds up
        #: over every reply of one process (measured 2026-12-05: 0.079 then 0.169).
        self.cost_base = cost_base
        #: The reply ended but agents it started in the background still run.
        self.waiting = False
        #: Claude Code task id -> key in :attr:`agents`.
        self._tasks: dict[str, str] = {}
        #: Message ids already inside the exact cost of the last ``result``.
        self._priced: set[str] = set()
        self.chat = chat_id
        self.title = title
        self.project = project
        self.origin = origin_of(text)
        self.book = book
        self._clock = clock
        self.started = clock()
        self.ended: float | None = None
        self.model: str | None = None
        #: message id -> (model, usage): the latest usage of every API message, sub-agents too.
        self._usage: dict[str, tuple[str | None, dict[str, Any]]] = {}
        self.context = 0
        self.tool: dict[str, str] | None = None
        self._tool_id: str | None = None
        self.tools = 0
        self.trail: list[str] = []
        #: tool_use_id of the Agent call -> the sub-agent's picture.
        self.agents: dict[str, dict[str, Any]] = {}
        self.cost: float | None = None  # exact, once the reply ended
        self.outcome: str | None = None
        #: When the page last heard about this run, and whether a later word is due.
        self.last_pulse = 0.0
        self.pulse_due = False

    # -- reading the stream --------------------------------------------
    def feed(self, obj: Any) -> bool:
        """Take one stream-json object; True when the picture changed."""
        if not isinstance(obj, dict):
            return False
        kind = obj.get("type")
        parent = obj.get("parent_tool_use_id") or None
        if kind == "system" and obj.get("subtype") == "init" and isinstance(obj.get("model"), str):
            self.model = obj["model"][:80]
            return True
        if kind == "system" and str(obj.get("subtype", "")).startswith("task_"):
            return self._task(obj)
        if kind == "assistant":
            return self._assistant(obj.get("message"), parent)
        if kind == "user":
            return self._user(obj.get("message"), parent)
        if kind == "result":
            return self._result(obj)
        return False

    def _assistant(self, message: Any, parent: str | None) -> bool:
        if not isinstance(message, dict):
            return False
        changed = False
        model = message.get("model") if isinstance(message.get("model"), str) else None
        if isinstance(message.get("id"), str) and isinstance(message.get("usage"), dict):
            self._usage[message["id"]] = (model, message["usage"])
            if parent is None:
                self.context = context_tokens(message["usage"]) or self.context
                self.model = model or self.model
            changed = True
        for block in message.get("content") or []:
            if not isinstance(block, dict) or block.get("type") != "tool_use":
                continue
            tool_id, name = block.get("id"), block.get("name")
            if not isinstance(tool_id, str) or not isinstance(name, str):
                continue
            name = name[:60]
            tool_input = block.get("input")
            if parent is None and name in AGENT_TOOLS:
                fields = tool_input if isinstance(tool_input, dict) else {}
                self.agents[tool_id] = {
                    "id": tool_id,
                    "kind": str(fields.get("subagent_type") or "general-purpose")[:40],
                    "label": str(fields.get("description") or "Sub-agent")[:80],
                    "tool": None, "steps": 0, "done": False, "ok": True,
                    "started": self._clock(), "ended": None,
                }
            elif parent is None:
                self.tool, self._tool_id = {"name": name, "summary": _summary(name, tool_input)}, tool_id
            elif parent in self.agents:
                agent = self.agents[parent]
                agent["tool"] = {"name": name, "summary": _summary(name, tool_input)}
                agent["steps"] += 1
            else:
                continue
            self.tools += 1
            self.trail = (self.trail + [name])[-TRAIL:]
            changed = True
        return changed

    def _user(self, message: Any, parent: str | None) -> bool:
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, list) or parent is not None:
            return False
        changed = False
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "tool_result":
                continue
            tool_id = block.get("tool_use_id")
            if tool_id in self.agents and not self.agents[tool_id]["done"]:
                agent = self.agents[tool_id]
                if agent.get("background"):
                    continue  # "launched" only: its task_notification says when it ends
                agent.update(done=True, ok=block.get("is_error") is not True, tool=None, ended=self._clock())
                changed = True
            elif tool_id is not None and tool_id == self._tool_id:
                self.tool, self._tool_id = None, None
                changed = True
        return changed

    def _task(self, obj: dict[str, Any]) -> bool:
        """An agent or background command Claude Code reports (task_started/progress/updated/notification)."""
        subtype, task_id = obj.get("subtype"), obj.get("task_id")
        if not isinstance(task_id, str) or not task_id or len(task_id) > 100:
            return False
        key = self._tasks.get(task_id)
        if subtype == "task_started":
            tool_id = obj.get("tool_use_id")
            if isinstance(tool_id, str) and tool_id in self.agents:
                key = tool_id
            else:
                key = key or f"task:{task_id}"
                if key not in self.agents:
                    task_type = str(obj.get("task_type") or "")
                    kind = obj.get("subagent_type") or (
                        "command" if "bash" in task_type or "shell" in task_type else task_type or "task")
                    self.agents[key] = {
                        "id": key, "kind": str(kind)[:40], "label": str(obj.get("description") or "Task")[:80],
                        "tool": None, "steps": 0, "done": False, "ok": True,
                        "started": self._clock(), "ended": None,
                    }
            if obj.get("is_backgrounded") is True:
                self.agents[key]["background"] = True
            self._tasks[task_id] = key
            return True
        agent = self.agents.get(key) if key else None
        if agent is None:
            return False
        usage = obj.get("usage") if isinstance(obj.get("usage"), dict) else {}
        if isinstance(usage.get("tool_uses"), int):
            agent["steps"] = max(agent["steps"], usage["tool_uses"])
        if subtype == "task_progress":
            if isinstance(obj.get("description"), str) and obj["description"].strip():
                agent["now"] = " ".join(obj["description"].split())[:80]
            return True
        patch = obj.get("patch") if isinstance(obj.get("patch"), dict) else {}
        status = obj.get("status") if subtype == "task_notification" else patch.get("status")
        if isinstance(status, str) and status.lower() in TASK_ENDED and not agent["done"]:
            agent.update(done=True, ok=status.lower() == "completed", tool=None, ended=self._clock())
            return True
        return False

    def running_agents(self) -> int:
        return sum(1 for agent in self.agents.values() if not agent["done"])

    def _result(self, obj: dict[str, Any]) -> bool:
        cost = obj.get("total_cost_usd")
        if isinstance(cost, (int, float)):
            self.cost = max(float(cost) - self.cost_base, 0.0)
            self._priced = set(self._usage)
        usage = obj.get("modelUsage")
        self.book.learn(usage)
        return True

    # -- the end -------------------------------------------------------
    def finish(self, outcome: str) -> None:
        """The reply ended (``outcome``: replied, posted, denied, failed, stopped)."""
        if self.ended is not None:
            return
        self.ended = self._clock()
        self.outcome = outcome
        self.tool = None
        for agent in self.agents.values():
            if not agent["done"]:
                agent.update(done=True, tool=None, ended=self.ended)
        self.book.add_run(self.cost_now(), int((self.ended - self.started) * 1000))

    def cost_now(self) -> float:
        """The exact cost of the replies that ended, plus an estimate for what came after."""
        guess = sum(weighted(usage) * self.book.rate(model or self.model)
                    for mid, (model, usage) in self._usage.items() if mid not in self._priced)
        return (self.cost or 0.0) + guess

    def tokens(self) -> dict[str, int]:
        total = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}
        for _, usage in self._usage.values():
            total["input"] += _num(usage.get("input_tokens"))
            total["output"] += _num(usage.get("output_tokens"))
            total["cache_read"] += _num(usage.get("cache_read_input_tokens"))
            total["cache_write"] += _num(usage.get("cache_creation_input_tokens"))
        return total

    def snapshot(self, status: str | None = None) -> dict[str, Any]:
        """What the page gets: plain JSON, times in epoch milliseconds."""
        now = self.ended or self._clock()
        return {
            "chat": self.chat, "title": self.title, "project": self.project, "origin": dict(self.origin),
            "status": self.outcome if self.ended else (status or "working"),
            "started": int(self.started * 1000), "ended": int(self.ended * 1000) if self.ended else None,
            "elapsed_ms": int((now - self.started) * 1000),
            "model": self.model, "cost": round(self.cost_now(), 4),
            "cost_exact": self.cost is not None and set(self._usage) <= self._priced,
            "waiting": self.waiting and not self.ended,
            "tokens": self.tokens(),
            "context": {"used": self.context, "window": self.book.window(self.model)},
            "tool": dict(self.tool) if self.tool else None, "tools": self.tools, "trail": list(self.trail),
            "agents": [{k: v for k, v in a.items() if k not in ("started", "ended")}
                       | {"ms": int(((a["ended"] or now) - a["started"]) * 1000)}
                       for a in self.agents.values()],
        }
