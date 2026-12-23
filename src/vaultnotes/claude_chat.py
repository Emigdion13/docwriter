"""The Claude space: a chat with Claude Code, drawn by the page.

Each chat runs one ``claude -p`` process in the notes folder (the same Claude
Code, login and ``~/.claude/CLAUDE.md`` as in a terminal).  The process stays
open between messages (``--input-format stream-json``: each message is one JSON
line on its stdin), so agents Claude started in the background keep working
after its reply ends, and when one finishes Claude Code starts a reply of its
own, which the page is told about with ``turn_start``.  The process closes once
it has been idle, with no agent running, for :data:`LIVE_IDLE_SECONDS`; the next
message then starts a new one that resumes the same session.  Claude Code prints
one JSON object per line (``--output-format stream-json``); this module turns
those into the few events the page draws (``text``, ``tool``, ``tool_result``,
``agent``, ``done``) and sends them as ``claude_event``, batched so a fast reply
does not flood the window.

Agents: a sub-agent's own messages are not drawn, but Claude Code reports each
agent it starts (``task_started`` / ``task_progress`` / ``task_notification``),
and those become ``agent`` events the page shows in a small panel: what each
agent is, what it is doing now, how many tools it has used, and whether it
finished.  The panel follows the agents, not the reply: a background agent can
still be working after the reply that started it has ended.

Stop interrupts the reply with Claude Code's own interrupt, which keeps the
process (and the session) open; Claude Code also stops the agents running in
it, and says so with ``task_*`` lines (tested with Claude Code 2.1.317: there
is no way to stop only the reply).  Only when Claude Code does not stop within
:data:`STOP_GRACE_SECONDS` is the process ended.  When the process ends while
agents are still running, the page gets ``agents_gone``.

The page never names a program, an argument, a session id or a permission
rule.  Python finds ``claude`` itself, builds every argument, keeps the session
ids, and works out an "Allow" rule only from a denial Claude Code reported.

Permissions: Claude Code runs in its default mode, so it reads freely but a
write or a command it does not already trust needs the user's OK.  Each turn
registers :mod:`vaultnotes.claude_permit` as Claude Code's permission-prompt
tool, so Claude *waits* while the page shows a pop-up (``permission``): Allow
once, Always allow (an exact rule kept in settings.json and passed to every
later turn), Always allow a folder or command prefix (kept in settings.json and
matched only by VaultNotes, see :func:`wide_rule`), Allow the tool for this
chat (memory only), or Deny.  Questions
an existing rule already answers, and anything that names the Encrypted vault,
are answered without a pop-up.  A question nobody answers in time is refused
and comes back at the end of the turn as a card, as before: Allow there adds a
rule for that chat and resumes the turn so Claude retries.  The Encrypted vault
folder is always denied.

Chat titles (the first words of the first message) and session ids are kept in
settings.json under ``claude`` so the list survives a restart; the messages
themselves stay in Claude Code's own history, which :func:`read_history` reads.

Queued messages: while a reply runs, the page may queue more messages
(:meth:`ClaudeManager.queue`).  Each turn registers :mod:`vaultnotes.claude_queue`
as a PostToolUse hook, which hands them to Claude after its next tool call
(``queue_delivered``).  What is still waiting when the reply ends goes out as
the next message (``queue_sent``), or back to the page (``queue_returned``) when
the reply was stopped, failed, or is waiting for an Allow.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path, PurePath
from typing import Any, Callable, Iterable

from vaultnotes import claude_permit, claude_queue, juno_policy
from vaultnotes.applog import log
from vaultnotes.claude_map import RECENT, Book, LiveRun
from vaultnotes.claude_runs import MAX_READ, RunLog
from vaultnotes.claude_paste import default_paste_root, is_pasted

#: Chats kept in settings.json, newest first.
MAX_CHATS_KEPT = 60
#: Projects: a name and instructions every chat in it starts with.
MAX_PROJECTS = 50
MAX_PROJECT_NAME_LENGTH = 60
MAX_INSTRUCTIONS_LENGTH = 8_000
#: Replies being written at once.
MAX_RUNNING = 15
#: The most text one message may hold (a pasted log is fine, a book is not).
MAX_PROMPT_LENGTH = 100_000
#: The most hidden context an inbox request may give its chat (rules and ids, not data).
MAX_CONTEXT_LENGTH = 20_000
#: The longest inbox thread key (``C0123:1796145180.024179``); same limit as the inbox.
MAX_THREAD_KEY = 120
MAX_TITLE_LENGTH = 60
#: How long the reader gathers output before sending one event.
FLUSH_SECONDS = 0.03
#: The Map space hears about a running reply at most this often.
PULSE_SECONDS = 0.5
#: A finished reply stays on the Map this long (the page fades it out).
MAP_LINGER_SECONDS = 45.0
#: After a job's last background agent ends, how long the Map waits for Claude's answer to it.
MAP_GRACE_SECONDS = 8.0
#: Longest one-line summary of a tool call, and longest result preview.
MAX_SUMMARY_LENGTH = 300
MAX_PREVIEW_LENGTH = 800
#: Most events one reopened chat shows, newest kept.
MAX_HISTORY_EVENTS = 400
#: A chat's process stays open this long after its last output when nothing is
#: running (no reply, no agent), then closes; the next message starts a new one.
LIVE_IDLE_SECONDS = 15 * 60
#: Most chat processes kept open at once: the one idle the longest closes first.
MAX_LIVE = 6
#: How long Stop waits for Claude Code to end the reply before ending the process.
STOP_GRACE_SECONDS = 8
#: How long a process may take to exit after its stdin closes before it is ended.
CLOSE_GRACE_SECONDS = 15
#: Task statuses after which an agent (or background command) is no longer running.
TASK_ENDED = frozenset({"completed", "failed", "killed", "stopped", "cancelled", "canceled", "error"})

#: Agents Claude Code starts: the system events that say what each one is doing.
TASK_SUBTYPES = frozenset({"task_started", "task_progress", "task_updated", "task_notification"})
TASK_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
MAX_AGENT_TITLE_LENGTH = 120
MAX_AGENT_LINE_LENGTH = 200
CHAT_ID_RE = re.compile(r"^[0-9a-f]{32}$")
SESSION_ID_RE = re.compile(r"^[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$")
#: Long enough for MCP tools (``mcp__<server>__<tool>``); a server name may have hyphens.
TOOL_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,127}$")

#: MCP tools whose success means an answer went out (a Slack message, a Jira
#: comment...).  Matched on the part after the last ``__``, so any server name works.
POST_TOOLS = frozenset({
    "slack_send_message", "slack_schedule_message",
    "addOrEditJiraIssueComment", "addCommentToJiraIssue", "createJiraIssue",
    "createConfluenceContent", "updateConfluenceContent",
    "createConfluenceFooterComment", "createConfluenceInlineComment",
})
#: What the chat list shows for each chat (see :meth:`_Chat.status`).
CHAT_STATUSES = ("working", "ask", "reply", "posted", "failed", "idle")
#: How a finished reply ended, kept with the chat.
OUTCOMES = frozenset({"replied", "posted", "failed", "denied", "stopped"})


def is_post_tool(name: Any) -> bool:
    """Whether a tool call that worked means something was posted for the user."""
    return isinstance(name, str) and name.startswith("mcp__") and name.rsplit("__", 1)[-1] in POST_TOOLS


#: Tools that change a file; an Allow rule for one is an ``Edit(path)`` rule.
EDIT_TOOLS = frozenset({"Write", "Edit", "MultiEdit", "NotebookEdit"})
#: Tools that run a command line.
SHELL_TOOLS = frozenset({"PowerShell", "Bash"})
#: MCP tools that act outside this PC (post, send, change a ticket...): never
#: "Always allow", so each one is asked about (PHI must not leave by accident).
OUTWARD_MCP_RE = re.compile(
    r"send|post|create|edit|update|delete|remove|transition|comment|write|schedule|upload|"
    r"add|publish|execute|destructive|move|assign|reply|react|invite|share|merge|deploy",
    re.IGNORECASE,
)
#: How long a permission pop-up waits before the question counts as refused.
PERMIT_TIMEOUT_SECONDS = 600
#: Most missed (timed-out) questions kept for the "Missed" list; the oldest go first.
MAX_MISSED = 50
#: Most "Always allow" rules kept, and the longest one.
MAX_ALWAYS_RULES = 500
MAX_RULE_LENGTH = 2000
#: What a saved rule may look like: ``Tool`` or ``Tool(specifier)``.
RULE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,127}(?:\(.+\))?$", re.DOTALL)

#: Slash commands that need Claude Code's own screen (a menu, a dialog or a
#: browser sign-in) and so do nothing useful under ``claude -p``.  Sending one
#: opens a terminal window running ``claude`` with that command instead.  Any
#: other slash command (a skill, ``/code-review``...) goes to ``claude -p`` as
#: an ordinary message, which already runs it.
TERMINAL_COMMANDS = frozenset({
    "mcp", "login", "logout", "config", "settings", "permissions", "allowed-tools", "model",
    "resume", "agents", "hooks", "memory", "doctor", "status", "plugin", "plugins", "ide",
    "theme", "vim", "keybindings", "terminal-setup", "privacy-settings", "upgrade", "fast",
})
#: Models the page may pick, as ``--model`` aliases (they work on Vertex too),
#: with the name shown in the dropdown.
MODELS: tuple[tuple[str, str], ...] = (
    ("opus", "Opus 5.5"),
    ("sonnet", "Sonnet 5.5"),
    ("haiku", "Haiku 5.5"),
    ("fable", "Fable 5.1"),
)
#: ``--effort`` levels, lowest first.
EFFORTS: tuple[str, ...] = ("low", "medium", "high", "xhigh", "max")
DEFAULT_MODEL = "opus"
DEFAULT_EFFORT = "high"

#: ``/name`` then, optionally, arguments on the same line.
SLASH_RE = re.compile(r"^/([a-z][a-z0-9_-]{0,40})(?:\s+(.*))?$")
MAX_TERMINAL_COMMAND_LENGTH = 300

Emit = Callable[[str, Any], None]
Spawn = Callable[[list[str], str, dict[str, str]], Any]


class ClaudeError(Exception):
    """A Claude-space problem with a user-facing code and message."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


# ----------------------------------------------------------------------
# Finding Claude Code, and what it is told
# ----------------------------------------------------------------------
def find_claude() -> str | None:
    """The ``claude`` program on this PC; nothing the page sent."""
    found = shutil.which("claude")
    if found:
        return found
    for name in ("claude.exe", "claude"):
        candidate = Path.home() / ".local" / "bin" / name
        if candidate.is_file():
            return str(candidate)
    return None


def deny_rules(encrypted_dir: Path | str) -> list[str]:
    """Rules that keep Claude out of the Encrypted vault (it holds PHI)."""
    base = Path(encrypted_dir).as_posix().rstrip("/")
    return [f"Read({base}/**)", f"Edit({base}/**)"]


def system_prompt(notes_root: Path | str, encrypted_dir: Path | str, phi_notes: bool = False) -> str:
    """Added to Claude Code's own prompt, on top of the user's CLAUDE.md.

    ``phi_notes`` is the "Vertex ready" check (Vertex session and an encrypted
    AI-Notes). Only then may Claude read PHI and put it where the company has a
    BAA (InfoSec, Nov 2026): AI-Notes, Jira, and Slack DMs/private channels.
    """
    phi_rule = (
        "This session is on Vertex (covered by the company BAA) and AI-Notes is encrypted. "
        "You may read PHI (row-level logs, DB rows, patient/MRN/FHIR ids) whenever the job needs it, "
        "and PHI may go in AI-Notes notes. Jira tickets may hold the PHI a ticket needs (Atlassian BAA). "
        "Slack may hold PHI only in DMs and private channels, never in public channels. "
        "Share only what the reader needs. Never put PHI in commits, code, PR descriptions, "
        "memory files or any other place. "
        if phi_notes else "Never put PHI in a note. Don't send PHI to Jira or Slack either. "
    )
    return (
        "You are running in the Claude space inside the VaultNotes app, which shows your replies "
        "in a chat window. "
        f"The notes folder is {notes_root}. "
        "Write notes only to the AI-Notes space, through notes.py. "
        f"Never open, list or search the Encrypted vault ({encrypted_dir}) or its key: it holds PHI. "
        f"{phi_rule}"
        "The user may share a SQL result they reviewed for PHI: read it with notes.py results "
        "(it fails when nothing is shared). Summarise findings in notes, but never paste its rows. "
        "A line like [Image: <path>] in a message is a picture the user pasted: open it with the Read tool. "
        "Keep replies readable in a narrow chat window. "
        "A ```mermaid code block in a reply is drawn as a diagram (flowchart, sequence, class, "
        "state, ER, timeline, mindmap...): use one when a picture explains it better than text, "
        "and prefer top-down layouts that fit the narrow window."
    )


def project_prompt(name: str, instructions: str) -> str:
    """What a project adds to the app prompt: its name and the user's instructions.

    The app's own rules come first and still win: a project cannot open the
    Encrypted vault or allow PHI where the app prompt forbids it.
    """
    text = f'\n\nThis chat is in the project "{name}".'
    if instructions.strip():
        text += (
            " The user's instructions for this project follow. Follow them unless they "
            "conflict with the rules above, which always win.\n"
            f"<project_instructions>\n{instructions.strip()}\n</project_instructions>"
        )
    return text


def context_prompt(context: str) -> str:
    """What an inbox request's hidden context adds to the prompt; the app's rules still win."""
    return (
        "\n\nThis chat was started by a tool on this PC, not typed by the user. The tool's "
        "instructions for this chat follow. Follow them unless they conflict with the rules above, "
        "which always win.\n"
        f"<request_context>\n{context.strip()}\n</request_context>"
    )


def hook_python() -> str:
    """The Python that runs the queue hook: ``python.exe`` rather than ``pythonw.exe``."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and (exe.parent / "python.exe").is_file():
        return str(exe.parent / "python.exe")
    return str(exe)


def helper_command(module: Any, flag: str) -> tuple[str, list[str]]:
    """``(command, args)`` that start one of the helpers Claude Code runs for a reply.

    From a checkout it is ``python -I <module>.py`` (``-I`` keeps the script's
    folder off ``sys.path``).  The built app has no python.exe and no .py files,
    so there it is ``VaultNotes.exe <flag>``, which ``run.py`` hands to the
    helper before any window code loads.
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).as_posix(), [flag]
    return Path(hook_python()).as_posix(), ["-I", Path(module.__file__).as_posix()]


def _queue_hooks(folder: Path | str) -> dict[str, Any]:
    command, args = helper_command(claude_queue, "--claude-queue-hook")
    hook = {
        "type": "command",
        "command": command,
        "args": [*args, Path(folder).as_posix()],
        "timeout": 10,
    }
    return {"hooks": {"PostToolUse": [{"matcher": "*", "hooks": [hook]}]}}


def queue_settings(folder: Path | str) -> str:
    """``--settings`` JSON adding the PostToolUse hook that hands over queued messages.

    The hook settings merge with the user's own (the PHI filter keeps running).
    """
    return json.dumps(_queue_hooks(folder))


def write_settings_file(path: Path | str, settings: dict[str, Any]) -> None:
    """Write a ``--settings`` file whole (temp file, then replace); raises OSError."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(settings, indent=1), encoding="utf-8")
    os.replace(temp, path)


def permit_config(folder: Path | str, timeout: float = PERMIT_TIMEOUT_SECONDS) -> str:
    """``--mcp-config`` JSON for the permission-prompt tool (:mod:`vaultnotes.claude_permit`).

    It is added to the user's own MCP servers, which keep working.
    """
    command, args = helper_command(claude_permit, "--claude-permit")
    server = {
        "type": "stdio",
        "command": command,
        "args": [*args, Path(folder).as_posix(), str(int(timeout))],
    }
    return json.dumps({"mcpServers": {claude_permit.SERVER_NAME: server}})


def build_args(
    exe: str,
    *,
    session_id: str | None,
    allowed: Iterable[str],
    denied: Iterable[str],
    prompt: str,
    model: str | None = None,
    effort: str | None = None,
    queue_folder: Path | str | None = None,
    permit_folder: Path | str | None = None,
    permit_timeout: float = PERMIT_TIMEOUT_SECONDS,
    settings_file: Path | str | None = None,
) -> list[str]:
    """The whole command line. Messages go in on stdin (:func:`user_line`), never here.

    With ``settings_file`` the allowed rules and the queue hook are written to
    that file and only its path goes on the command line: Windows refuses a
    command line over 32,767 characters (WinError 206, a FileNotFoundError),
    and a long "Always allow" list passes that.  Writing it may raise OSError.
    The Encrypted-vault deny rules stay on the command line either way.
    """
    allowed = sorted(set(allowed))
    settings: dict[str, Any] = _queue_hooks(queue_folder) if queue_folder is not None else {}
    if settings_file is not None and allowed:
        settings["permissions"] = {"allow": allowed}
        allowed = []
    argv = [
        exe,
        "-p",
        "--input-format", "stream-json",
        "--output-format", "stream-json",
        "--verbose",
        "--include-partial-messages",
        "--permission-mode", "default",
        "--append-system-prompt", prompt,
    ]
    if permit_folder is not None:
        # One config per --mcp-config (it takes several values; the next "--" ends it).
        argv += [
            "--mcp-config", permit_config(permit_folder, permit_timeout),
            "--permission-prompt-tool", claude_permit.PROMPT_TOOL,
        ]
    if settings and settings_file is not None:
        write_settings_file(settings_file, settings)
        argv += ["--settings", str(settings_file)]
    elif settings:
        argv += ["--settings", json.dumps(settings)]
    argv += _choice_args(model, effort)
    if session_id:
        argv += ["--resume", session_id]
    if allowed:
        argv += ["--allowedTools", *allowed]
    denied = list(denied)
    if denied:
        argv += ["--disallowedTools", *denied]
    return argv


def user_line(text: str) -> bytes:
    """One message for a running process's stdin (``--input-format stream-json``)."""
    message = {"type": "user", "message": {"role": "user", "content": text}}
    return (json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8")


def interrupt_line(request_id: str) -> bytes:
    """Claude Code's own interrupt: it ends the reply and leaves background agents running."""
    request = {"type": "control_request", "request_id": request_id, "request": {"subtype": "interrupt"}}
    return (json.dumps(request) + "\n").encode("utf-8")


def clean_choice(model: Any, effort: Any) -> tuple[str, str]:
    """``(model, effort)`` when both are on the lists, else :class:`ClaudeError`."""
    if model not in {value for value, _ in MODELS}:
        raise ClaudeError("invalid_input", "Pick a model from the list.")
    if effort not in EFFORTS:
        raise ClaudeError("invalid_input", "Pick an effort level from the list.")
    return model, effort


def _choice_args(model: str | None, effort: str | None) -> list[str]:
    """``--model`` / ``--effort``, only for values on the lists."""
    argv: list[str] = []
    if model in {value for value, _ in MODELS}:
        argv += ["--model", model]
    if effort in EFFORTS:
        argv += ["--effort", effort]
    return argv


def terminal_command(text: Any) -> str | None:
    """The command line when ``text`` is a slash command that needs a terminal, else None."""
    if not isinstance(text, str):
        return None
    text = text.strip()
    match = SLASH_RE.match(text)
    if not match or match.group(1) not in TERMINAL_COMMANDS:
        return None
    if len(text) > MAX_TERMINAL_COMMAND_LENGTH or not text.isprintable():
        return None  # one short line; a newline or control character is not a command
    return text


def build_terminal_args(
    exe: str, *, command: str, denied: Iterable[str], prompt: str,
    model: str | None = None, effort: str | None = None,
) -> list[str]:
    """``claude`` on its own screen, starting with ``command``.

    The same Encrypted-vault deny rules and app prompt as a chat turn.  No
    ``--resume``: a second process writing to a running chat's session would
    split its history, and these commands do not need the conversation.
    """
    argv = [exe, "--permission-mode", "default", "--append-system-prompt", prompt]
    argv += _choice_args(model, effort)
    denied = list(denied)
    if denied:
        argv += ["--disallowedTools", *denied]
    # "--" so the command can never be read as an option.
    return argv + ["--", command]


# ----------------------------------------------------------------------
# Turning Claude Code's lines into page events
# ----------------------------------------------------------------------
def _one_line(value: Any, limit: int = MAX_SUMMARY_LENGTH) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def task_state(status: Any) -> str | None:
    """``running``, ``done``, ``failed`` or ``stopped`` for a Claude Code task status; None when unknown."""
    if not isinstance(status, str) or not status:
        return None
    status = status.lower()
    if status in ("pending", "running", "started", "in_progress"):
        return "running"
    if status in ("completed", "complete", "done", "success"):
        return "done"
    if "fail" in status or "error" in status:
        return "failed"
    return "stopped"  # killed, stopped, cancelled...


def summarize_tool(name: str, tool_input: Any) -> str:
    """One line saying what a tool call does, for the collapsed row."""
    data = tool_input if isinstance(tool_input, dict) else {}

    def pick(*keys: str) -> str:
        for key in keys:
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return value
        return ""

    if name in EDIT_TOOLS or name == "Read":
        return _one_line(pick("file_path", "notebook_path", "path"))
    if name in SHELL_TOOLS:
        return _one_line(pick("command", "description"))
    if name == "Glob":
        return _one_line(pick("pattern"))
    if name == "Grep":
        where = pick("path")
        return _one_line(pick("pattern") + (f"  in {where}" if where else ""))
    if name == "WebFetch":
        return _one_line(pick("url"))
    if name == "WebSearch":
        return _one_line(pick("query"))
    return _one_line(pick("description", "prompt", "skill", "command", "file_path", "path", "query", "pattern"))


def _result_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            block.get("text", "") for block in content if isinstance(block, dict) and block.get("type") == "text"
        )
    return ""


def _preview(content: Any) -> str:
    text = _result_text(content).strip()
    return text if len(text) <= MAX_PREVIEW_LENGTH else text[:MAX_PREVIEW_LENGTH] + "…"


def _posix(path: str) -> str:
    return PurePath(path).as_posix()


def allow_rule(denial: dict[str, Any], scope: str, encrypted_dir: Path | str | None = None) -> str | None:
    """The ``--allowedTools`` rule for one reported denial, or None.

    ``scope`` is ``"exact"`` (this file or this command only) or ``"tool"``
    (every use of the tool in this chat).  Built from what Claude Code reported,
    never from anything the page sent.
    """
    name = denial.get("tool_name")
    data = denial.get("tool_input")
    if not isinstance(name, str) or not TOOL_NAME_RE.match(name) or not isinstance(data, dict):
        return None
    if scope == "tool":
        return name
    if scope != "exact":
        return None
    if name in EDIT_TOOLS:
        path = data.get("file_path") or data.get("notebook_path")
        if not isinstance(path, str) or not path.strip() or any(ch in path for ch in "()*?[]\n"):
            return None
        posix = _posix(path)
        if encrypted_dir is not None:
            vault = Path(encrypted_dir).as_posix().rstrip("/").casefold()
            if posix.casefold() == vault or posix.casefold().startswith(vault + "/"):
                return None
        return f"Edit({posix})"
    if name in SHELL_TOOLS:
        command = data.get("command")
        if not isinstance(command, str) or not command.strip():
            return None
        if any(ch in command for ch in "()*\n\r") or command.rstrip().endswith(":"):
            return None  # a rule cannot spell these exactly
        return f"{name}({command.strip()})"
    if name == "WebFetch":
        url = data.get("url")
        host = re.match(r"^https?://([A-Za-z0-9.-]+)(?:[:/?#]|$)", url) if isinstance(url, str) else None
        return f"WebFetch(domain:{host.group(1)})" if host else None
    if name.startswith("mcp__"):
        return name  # an MCP tool takes no specifier: the tool itself is the narrowest rule
    return None


def request_rule(request: dict[str, Any], scope: str, encrypted_dir: Path | str | None = None) -> str | None:
    """:func:`allow_rule` for a permission-tool question (``input`` rather than ``tool_input``)."""
    return allow_rule({"tool_name": request.get("tool_name"), "tool_input": request.get("input")}, scope, encrypted_dir)


def always_rule(request: dict[str, Any], encrypted_dir: Path | str | None = None) -> str | None:
    """The rule "Always allow" saves for one question, or None when it may not be saved.

    Always the exact rule (this file, this command, this site), never a whole
    tool, and never an MCP tool that acts outside this PC.
    """
    rule = request_rule(request, "exact", encrypted_dir)
    if rule is None or len(rule) > MAX_RULE_LENGTH:
        return None
    name = request.get("tool_name")
    if isinstance(name, str) and name.startswith("mcp__"):
        if OUTWARD_MCP_RE.search(name.rsplit("__", 1)[-1]):
            return None
    return rule


# ----------------------------------------------------------------------
# "Always allow" for a folder or a command prefix (wide rules)
# ----------------------------------------------------------------------
# An exact rule only ever matches that one file or that one command line, so
# the list filled up with rules that never matched again.  A wide rule covers a
# folder (``Edit(<folder>/**)``) or a command prefix (``Bash(git diff:*)``).
# Only VaultNotes matches wide rules (``wide_covers``, from the permission
# pop-up path); they are never passed to Claude Code, so the checks below,
# and the Encrypted-vault refusal before them, always apply.

#: Characters that join, redirect, substitute or group commands.  A command
#: holding one is never offered a prefix rule, nor matched by one.
COMPOUND_CHARS = frozenset("&|;<>`$(){}\n\r")
#: A program name as it may start a prefix rule: no path, no extension.
PROGRAM_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,40}$")
#: A subcommand word: letters and hyphens only (no hash, id, path or option).
SUBCOMMAND_RE = re.compile(r"^[a-z][a-z-]{0,40}$")
#: Programs whose next words name what they do, and how many to keep.
SUBCOMMAND_DEPTH = {
    "git": 1, "gh": 2, "az": 4, "npm": 2, "pnpm": 2, "yarn": 2, "dotnet": 1, "kubectl": 1,
    "pip": 1, "uv": 1, "cargo": 1, "go": 1, "terraform": 1, "func": 1, "winget": 1, "sdm": 1,
}
#: Programs never offered a prefix rule: they run any code, delete or move
#: files, change the system, or reach other machines.
WIDE_REFUSED_PROGRAMS = frozenset({
    "rm", "rmdir", "del", "erase", "rd", "mv", "move", "cp", "copy", "sudo", "su", "runas",
    "bash", "sh", "zsh", "fish", "cmd", "powershell", "pwsh", "wsl", "python", "python3", "py",
    "pythonw", "node", "deno", "bun", "npx", "pnpx", "bunx", "java", "perl", "ruby", "php",
    "eval", "exec", "source", "env", "xargs", "nohup", "start", "find", "sed", "awk", "tee",
    "truncate", "shred", "dd", "chmod", "chown", "icacls", "takeown", "attrib", "setx",
    "curl", "wget", "ssh", "scp", "sftp", "rsync", "ftp", "nc", "ncat", "telnet", "docker",
    "reg", "regedit", "schtasks", "net", "netsh", "taskkill", "kill", "format", "diskpart",
    "msiexec", "certutil", "bitsadmin", "mshta", "rundll32", "regsvr32", "wmic",
    "invoke-expression", "iex", "invoke-command", "icm", "start-process", "saps",
    "remove-item", "ri", "set-content", "sc", "add-content", "ac", "out-file", "new-item", "ni",
    "copy-item", "cpi", "move-item", "mi", "rename-item", "rni", "invoke-webrequest", "iwr",
    "invoke-restmethod", "irm", "set-executionpolicy", "stop-process", "spps",
})
#: Subcommands that push, post, delete, undo work or change config: no prefix rule.
WIDE_REFUSED_WORDS = frozenset({
    "push", "reset", "clean", "rm", "rebase", "restore", "checkout", "switch", "config",
    "filter-branch", "gc", "prune", "update-ref", "stash", "branch", "tag", "remote", "worktree",
    "submodule", "am", "cherry-pick", "revert", "send", "post", "create", "edit", "update",
    "delete", "remove", "transition", "comment", "write", "upload", "add", "publish", "execute",
    "merge", "deploy", "invoke", "apply", "destroy", "exec", "set", "api", "uninstall", "install",
    "login", "logout",
})
#: Folder names a folder rule may never be for, or reach into.
WIDE_REFUSED_SEGMENTS = frozenset({".claude", ".git", ".ssh", ".gnupg", ".aws", ".azure", ".kube"})


def _home() -> Path:
    return Path.home()


def _simple_words(command: Any) -> list[str] | None:
    """The words of a one-command line, or None for anything joined, redirected or substituted."""
    if not isinstance(command, str) or any(ch in COMPOUND_CHARS for ch in command):
        return None
    words = command.split()
    return words or None


def command_prefix(command: Any) -> list[str] | None:
    """The words a prefix rule for ``command`` keeps (``["git", "diff"]``), or None."""
    words = _simple_words(command)
    if not words or not PROGRAM_RE.match(words[0]) or words[0].casefold() in WIDE_REFUSED_PROGRAMS:
        return None
    prefix = [words[0]]
    for word in words[1:1 + SUBCOMMAND_DEPTH.get(words[0].casefold(), 0)]:
        if not SUBCOMMAND_RE.match(word):
            break
        prefix.append(word)
    if any(word.casefold() in WIDE_REFUSED_WORDS for word in prefix[1:]):
        return None
    return prefix


def _clean_absolute(path: Any) -> PurePath | None:
    """``path`` when it is absolute and has no ``.``/``..`` parts, else None."""
    if not isinstance(path, str) or not path.strip() or any(ch in path for ch in "()*?[]\n\r"):
        return None
    pure = PurePath(path)
    if not pure.is_absolute() or any(part in (".", "..") for part in pure.parts):
        return None
    return pure


def _inside(child: str, parent: str) -> bool:
    """Whether posix path ``child`` is ``parent`` or below it (case-insensitive)."""
    child, parent = child.casefold().rstrip("/"), parent.casefold().rstrip("/")
    return child == parent or child.startswith(parent + "/")


def folder_ok(folder: Any, encrypted_dir: Path | str | None = None, home: Path | None = None) -> bool:
    """Whether a folder rule may cover ``folder`` (a posix path string)."""
    pure = _clean_absolute(folder)
    if pure is None or len(pure.parts) < 3:
        return False  # a drive root or a folder right below it
    if any(part.casefold() in WIDE_REFUSED_SEGMENTS for part in pure.parts):
        return False
    posix = pure.as_posix()
    home_posix = (home or _home()).as_posix()
    if _inside(home_posix, posix):
        return False  # the home folder or one of its parents
    appdata = home_posix + "/AppData"
    if _inside(posix, appdata) and not _inside(posix, appdata + "/Local/Temp"):
        return False  # app settings and keys live here (VaultNotes' own included)
    if encrypted_dir is not None:
        vault = Path(encrypted_dir).as_posix()
        if _inside(posix, vault) or _inside(vault, posix):
            return False
    return True


def _repo_or_parent(path: PurePath, home: Path) -> Path:
    """The git repo holding ``path``, else the folder it is in."""
    parent = Path(path).parent
    for folder in (parent, *parent.parents):
        if _inside(home.as_posix(), folder.as_posix()):
            break  # never look at or above the home folder
        if (folder / ".git").exists():
            return folder
    return parent


def wide_rule(
    request: dict[str, Any], encrypted_dir: Path | str | None = None, home: Path | None = None,
) -> tuple[str, str] | None:
    """``(rule, label)`` for "Always allow" a folder or a command prefix, or None.

    Built from what Claude Code asked, never from anything the page sent.
    """
    name, data = request.get("tool_name"), request.get("input")
    if not isinstance(name, str) or not isinstance(data, dict):
        return None
    home = home or _home()
    if name in EDIT_TOOLS:
        path = _clean_absolute(data.get("file_path") or data.get("notebook_path"))
        if path is None:
            return None
        folder = _repo_or_parent(path, home).as_posix()
        if not folder_ok(folder, encrypted_dir, home):
            return None
        return f"Edit({folder}/**)", f"Always allow edits in {folder}"
    if name in SHELL_TOOLS:
        prefix = command_prefix(data.get("command"))
        if prefix is None:
            return None
        text = " ".join(prefix)
        rule = f"{name}({text}:*)"
        return (rule, f"Always allow {text} …") if len(rule) <= MAX_RULE_LENGTH else None
    return None


def is_wide_rule(rule: str) -> bool:
    """Whether a saved rule is a folder or prefix rule (VaultNotes matches those itself)."""
    if rule.startswith("Edit(") and rule.endswith("/**)"):
        return True
    return rule.startswith(tuple(f"{tool}(" for tool in SHELL_TOOLS)) and rule.endswith(":*)")


def wide_covers(
    rules: Iterable[str], request: dict[str, Any], encrypted_dir: Path | str | None = None,
    home: Path | None = None,
) -> bool:
    """Whether a folder or prefix rule in ``rules`` allows this request.

    Each rule is checked again here (a hand-edited settings.json must not
    widen anything), and so is the request itself.
    """
    name, data = request.get("tool_name"), request.get("input")
    if not isinstance(name, str) or not isinstance(data, dict):
        return False
    home = home or _home()
    wide = [rule for rule in rules if is_wide_rule(rule)]
    if name in EDIT_TOOLS:
        path = _clean_absolute(data.get("file_path") or data.get("notebook_path"))
        if path is None or any(part.casefold() in WIDE_REFUSED_SEGMENTS for part in path.parts):
            return False
        posix = path.as_posix()
        for rule in wide:
            folder = rule[len("Edit("):-len("/**)")] if rule.startswith("Edit(") else None
            if folder and folder_ok(folder, encrypted_dir, home) and _inside(posix, folder) \
                    and folder_ok(Path(path).parent.as_posix(), encrypted_dir, home):
                return True
        return False
    if name in SHELL_TOOLS:
        words = _simple_words(data.get("command"))
        if not words:
            return False
        for rule in wide:
            if not rule.startswith(f"{name}("):
                continue
            prefix = rule[len(name) + 1:-len(":*)")].split()
            if prefix and words[:len(prefix)] == prefix and command_prefix(" ".join(prefix)) == prefix:
                return True
    return False


def _strings(value: Any, depth: int = 0) -> Iterable[str]:
    """Every string inside a tool's input (a few levels deep)."""
    if isinstance(value, str):
        yield value
    elif depth < 4 and isinstance(value, dict):
        for item in value.values():
            yield from _strings(item, depth + 1)
    elif depth < 4 and isinstance(value, list):
        for item in value:
            yield from _strings(item, depth + 1)


def names_folder(tool_input: Any, folder: Path | str, cwd: Path | str | None = None) -> bool:
    """Whether any text in ``tool_input`` names ``folder``, as a full path or relative to ``cwd``."""
    full = Path(folder).as_posix().rstrip("/").casefold()
    forms = {full}
    if cwd is not None:
        base = Path(cwd).as_posix().rstrip("/").casefold()
        if full.startswith(base + "/"):
            forms.add(full[len(base) + 1:])
    for text in _strings(tool_input):
        flat = text.replace("\\", "/").casefold()
        if any(form and form in flat for form in forms):
            return True
    return False


#: How Claude Code's compaction summary starts; saved as a "user" message, but nobody typed it.
COMPACT_SUMMARY_PREFIX = "This session is being continued from a previous conversation"


def is_hook_block(content: Any) -> bool:
    """Whether a tool result is a PreToolUse hook refusing the call (not a permission denial).

    Claude Code reports these in ``permission_denials`` too, but allowing the
    tool cannot change a hook's answer, so no "Allow" card is shown for them.
    """
    if isinstance(content, list):
        content = " ".join(b.get("text", "") for b in content if isinstance(b, dict) and isinstance(b.get("text"), str))
    return isinstance(content, str) and content.lstrip().startswith("PreToolUse:") and "hook error" in content[:400]


def compacted_event(obj: dict[str, Any]) -> dict[str, Any]:
    """A ``compact_boundary`` line (live or saved) as the page's ``compacted`` divider."""
    meta = obj.get("compact_metadata") or obj.get("compactMetadata") or {}
    meta = meta if isinstance(meta, dict) else {}
    event: dict[str, Any] = {"kind": "compacted", "trigger": "auto" if meta.get("trigger") == "auto" else "manual"}
    for key, out in (("pre_tokens", "before"), ("preTokens", "before"), ("post_tokens", "after"), ("postTokens", "after")):
        if isinstance(meta.get(key), int) and meta[key] >= 0:
            event[out] = meta[key]
    return event


class Translator:
    """Reads Claude Code's JSON lines one at a time and yields page events."""

    def __init__(self) -> None:
        self.session_id: str | None = None
        self._message_id: str | None = None
        self._streamed: set[str] = set()
        self._tools: set[str] = set()
        #: tool_use_ids of the calls that post (see :func:`is_post_tool`).
        self._post_calls: set[str] = set()
        #: A Slack message, Jira comment... went out in this turn.
        self.posted = False
        self.finished = False
        #: Tool calls a PreToolUse hook refused in this reply (no "Allow" card for them).
        self.hook_blocked: set[str] = set()

    def begin(self) -> None:
        """A new reply in the same process: its ``result`` is still to come."""
        self.finished = False
        self.hook_blocked = set()
        self.posted = False

    def feed(self, obj: Any) -> list[dict[str, Any]]:
        if not isinstance(obj, dict):
            return []
        kind = obj.get("type")
        session = obj.get("session_id")
        if isinstance(session, str) and SESSION_ID_RE.match(session):
            self.session_id = session
        if kind == "system":
            subtype = obj.get("subtype")
            if subtype in ("status", "compact_boundary"):
                if obj.get("parent_tool_use_id"):
                    return []  # an agent compacting its own context
                if subtype == "compact_boundary":
                    return [compacted_event(obj)]
                # Compaction can take a minute with no other output: say so instead of looking frozen.
                return [{"kind": "status", "status": "compacting" if obj.get("status") == "compacting" else ""}]
            return self._task(obj)
        if obj.get("parent_tool_use_id"):
            return []  # a sub-agent's own chatter; the agent panel says what it is doing
        if kind == "stream_event":
            return self._stream(obj.get("event"))
        if kind == "assistant":
            return self._assistant(obj.get("message"))
        if kind == "user":
            return self._user(obj.get("message"))
        if kind == "result":
            return [self._result(obj)]
        return []

    def _stream(self, event: Any) -> list[dict[str, Any]]:
        if not isinstance(event, dict):
            return []
        if event.get("type") == "message_start":
            message = event.get("message")
            self._message_id = message.get("id") if isinstance(message, dict) else None
        elif event.get("type") == "content_block_delta":
            delta = event.get("delta")
            if isinstance(delta, dict) and delta.get("type") == "text_delta" and isinstance(delta.get("text"), str):
                if self._message_id:
                    self._streamed.add(self._message_id)
                return [{"kind": "text", "text": delta["text"]}]
        return []

    def _assistant(self, message: Any) -> list[dict[str, Any]]:
        if not isinstance(message, dict) or not isinstance(message.get("content"), list):
            return []
        out: list[dict[str, Any]] = []
        for block in message["content"]:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text" and isinstance(block.get("text"), str):
                # Already drawn from the deltas unless partial output was off.
                if message.get("id") not in self._streamed and block["text"].strip():
                    out.append({"kind": "text", "text": block["text"]})
            elif block.get("type") == "tool_use":
                tool_id, name = block.get("id"), block.get("name")
                if isinstance(tool_id, str) and isinstance(name, str) and tool_id not in self._tools:
                    self._tools.add(tool_id)
                    if is_post_tool(name):
                        self._post_calls.add(tool_id)
                    out.append({
                        "kind": "tool", "id": tool_id, "name": name[:60],
                        "summary": summarize_tool(name, block.get("input")),
                    })
        return out

    def _user(self, message: Any) -> list[dict[str, Any]]:
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, list):
            return []
        for block in content:
            if (isinstance(block, dict) and block.get("type") == "tool_result" and block.get("is_error") is True
                    and isinstance(block.get("tool_use_id"), str) and is_hook_block(block.get("content"))):
                self.hook_blocked.add(block["tool_use_id"])
            if (isinstance(block, dict) and block.get("type") == "tool_result"
                    and block.get("tool_use_id") in self._post_calls and block.get("is_error") is not True):
                self.posted = True
        return [
            {
                "kind": "tool_result", "id": block.get("tool_use_id"),
                "ok": block.get("is_error") is not True, "preview": _preview(block.get("content")),
            }
            for block in content
            if isinstance(block, dict) and block.get("type") == "tool_result"
            and isinstance(block.get("tool_use_id"), str)
        ]

    def _task(self, obj: dict[str, Any]) -> list[dict[str, Any]]:
        """An agent (or background command) Claude Code started, as one ``agent`` event.

        Claude Code reports each one as ``task_started``, then ``task_progress``
        (what it is doing now, in a few words), then ``task_updated`` /
        ``task_notification`` when it ends.  Only short, cleaned fields go on.
        """
        subtype = obj.get("subtype")
        task_id = obj.get("task_id")
        if subtype not in TASK_SUBTYPES or not isinstance(task_id, str) or not TASK_ID_RE.match(task_id):
            return []
        event: dict[str, Any] = {"kind": "agent", "id": task_id}
        if subtype == "task_started":
            kind = obj.get("subagent_type") if isinstance(obj.get("subagent_type"), str) else ""
            if not kind:
                task_type = str(obj.get("task_type") or "")
                kind = "command" if "bash" in task_type or "shell" in task_type else task_type
            event.update({
                "state": "running",
                "title": _one_line(obj.get("description") or "Agent", MAX_AGENT_TITLE_LENGTH),
                "type": _one_line(kind, 60),
                "background": obj.get("is_backgrounded") is True,
            })
        elif subtype == "task_progress":
            event["state"] = "running"
            if isinstance(obj.get("description"), str) and obj["description"].strip():
                event["now"] = _one_line(obj["description"], MAX_AGENT_LINE_LENGTH)
        else:
            patch = obj.get("patch") if isinstance(obj.get("patch"), dict) else {}
            state = task_state(obj.get("status") if subtype == "task_notification" else patch.get("status"))
            if state is None:
                return []
            event["state"] = state
            if subtype == "task_notification" and isinstance(obj.get("summary"), str) and obj["summary"].strip():
                event["now"] = _one_line(obj["summary"], MAX_AGENT_LINE_LENGTH)
        usage = obj.get("usage") if isinstance(obj.get("usage"), dict) else {}
        if isinstance(usage.get("tool_uses"), int) and usage["tool_uses"] >= 0:
            event["tools"] = usage["tool_uses"]
        if isinstance(usage.get("duration_ms"), int) and usage["duration_ms"] >= 0:
            event["ms"] = usage["duration_ms"]
        return [event]

    def _result(self, obj: dict[str, Any]) -> dict[str, Any]:
        self.finished = True
        failed = obj.get("is_error") is True or obj.get("subtype") not in (None, "success")
        error = None
        if failed:
            text = obj.get("result") if isinstance(obj.get("result"), str) else ""
            error = _one_line(text or obj.get("subtype") or "Claude Code stopped with an error.", 400)
        denials = []
        for item in obj.get("permission_denials") or []:
            if isinstance(item, dict) and isinstance(item.get("tool_use_id"), str):
                denials.append(item)
        return {
            "kind": "done", "ok": not failed, "error": error, "denials": denials,
            "cost": obj.get("total_cost_usd") if isinstance(obj.get("total_cost_usd"), (int, float)) else None,
            "ms": obj.get("duration_ms") if isinstance(obj.get("duration_ms"), int) else None,
        }


# ----------------------------------------------------------------------
# Reopening a chat: Claude Code's own history file
# ----------------------------------------------------------------------
def history_path(session_id: str, cwd: Path | str, home: Path | None = None) -> Path:
    """``~/.claude/projects/<folder, non-letters as dashes>/<session>.jsonl``."""
    slug = re.sub(r"[^A-Za-z0-9]", "-", str(cwd))
    return (home or Path.home()) / ".claude" / "projects" / slug / f"{session_id}.jsonl"


def read_history(session_id: str, cwd: Path | str, home: Path | None = None) -> list[dict[str, Any]]:
    """What was said, as page events (``user`` added); empty when it cannot be read."""
    if not SESSION_ID_RE.match(session_id):
        return []
    path = history_path(session_id, cwd, home)
    events: list[dict[str, Any]] = []
    tools = Translator()
    after_compaction = False  # the next "user" line may be the summary, which nobody typed
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(obj, dict) or obj.get("isSidechain") or obj.get("isMeta"):
                    continue
                if obj.get("type") == "system" and obj.get("subtype") == "compact_boundary":
                    events.append(compacted_event(obj))
                    after_compaction = True
                    continue
                if obj.get("type") == "user":
                    message = obj.get("message")
                    content = message.get("content") if isinstance(message, dict) else None
                    summary, after_compaction = _is_compact_summary(obj, content, after_compaction), False
                    if summary:
                        continue
                    if isinstance(content, str):
                        text = content.strip()
                        if text and not text.startswith("<"):
                            events.append({"kind": "user", "text": text[:MAX_PROMPT_LENGTH]})
                    elif isinstance(content, list):
                        parts = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
                        text = "\n".join(parts).strip()
                        if text and not text.startswith("<"):
                            events.append({"kind": "user", "text": text[:MAX_PROMPT_LENGTH]})
                        events += tools._user(message)
                elif obj.get("type") == "assistant":
                    message = obj.get("message")
                    if isinstance(message, dict):
                        # No deltas in a saved file: every text block counts.
                        events += tools._assistant({**message, "id": None})
    except OSError:
        return []
    return events[-MAX_HISTORY_EVENTS:]


def _is_compact_summary(obj: dict[str, Any], content: Any, after_compaction: bool) -> bool:
    """Claude Code's compaction summary: flagged, or the first user line after a boundary with its wording."""
    if obj.get("isCompactSummary") is True:
        return True
    if not after_compaction:
        return False
    if isinstance(content, list):
        content = "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and isinstance(b.get("text"), str))
    return isinstance(content, str) and content.lstrip().startswith(COMPACT_SUMMARY_PREFIX)


# ----------------------------------------------------------------------
# Chats and the running process
# ----------------------------------------------------------------------
def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def clean_title(text: str) -> str:
    line = next((ln for ln in text.splitlines() if ln.strip()), "")
    line = "".join(ch for ch in line if ch.isprintable()).strip()
    return line if len(line) <= MAX_TITLE_LENGTH else line[: MAX_TITLE_LENGTH - 1].rstrip() + "…"


def clean_project_name(text: Any) -> str:
    line = clean_title(text) if isinstance(text, str) else ""
    return line[:MAX_PROJECT_NAME_LENGTH]


def clean_instructions(text: Any) -> str:
    if not isinstance(text, str):
        return ""
    # Printable text, new lines and tabs; nothing that could break the prompt.
    kept = "".join(ch for ch in text.replace("\r\n", "\n") if ch.isprintable() or ch in "\n\t")
    return kept.strip()[:MAX_INSTRUCTIONS_LENGTH]


class _Project:
    def __init__(self, project_id: str, name: str, instructions: str = "", updated: str = "") -> None:
        self.id = project_id
        self.name = name
        self.instructions = instructions
        self.updated = updated or _now()

    def saved(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "instructions": self.instructions, "updated": self.updated}


class _Chat:
    def __init__(
        self, chat_id: str, title: str, session_id: str | None = None, updated: str = "",
        project: str | None = None, outcome: str | None = None, unseen: bool = False,
        context: str = "",
        thread: str = "",
    ) -> None:
        self.id = chat_id
        #: Rules a tool sent with an inbox request: in the system prompt, never on screen.
        self.context = context
        #: The inbox conversation this chat carries (a Slack thread): its follow-ups come here.
        self.thread = thread
        self.title = title
        self.session_id = session_id
        self.updated = updated or _now()
        #: The project this chat belongs to, or None.
        self.project = project
        #: How the last reply ended (one of :data:`OUTCOMES`), or None.
        self.outcome = outcome
        #: The last reply ended and the user has not opened the chat since.
        self.unseen = unseen
        #: Rules the user allowed in this chat; memory only.
        self.allowed: set[str] = set()
        #: tool_use_id -> the denial Claude Code reported at the last turn's end.
        self.denials: dict[str, dict[str, Any]] = {}
        #: The chat's open Claude Code process (it may be idle), or None.
        self.live: "_Turn | None" = None
        #: The same process while a reply is being written in it, else None.
        self.turn: "_Turn | None" = None
        #: queue id -> text: queued for the running reply and not yet seen by Claude.
        self.queued: dict[str, str] = {}
        #: Where the last message was sent from (``send``'s keyword arguments),
        #: so a queued message left over can go out as the next one.
        self.opts: dict[str, Any] = {}
        #: Permission questions on screen: ask id -> request (tool_name, input, tool_use_id).
        self.asks: dict[str, dict[str, Any]] = {}
        #: Ask ids already looked at in the running turn.
        self.seen_asks: set[str] = set()
        #: tool_use_ids the user refused in the pop-up: no card for them at the end.
        self.refused: set[str] = set()

    def status(self, agents: int = 0) -> str:
        """What the chat list shows.

        ``working``: replying, or agents still run after the reply.  ``ask``: a
        pop-up (the reply's or an agent's) or an Allow card waits for the user.
        ``reply``: a reply ended and the chat was not opened since.  ``posted``:
        the last reply posted (Slack, Jira...).  ``failed``: the last reply
        ended with an error.  ``idle``: nothing to do.
        """
        if self.asks:
            return "ask"
        if self.turn is not None:
            return "working"
        if self.outcome == "failed":
            return "failed"
        if self.outcome == "denied":
            return "ask"
        if agents:
            return "working"  # Claude Code replies again when they finish
        if self.outcome == "posted":
            return "posted"
        return "reply" if self.unseen else "idle"

    def public(self) -> dict[str, Any]:
        live = self.live
        agents = live.running_tasks() if live is not None else 0
        return {"id": self.id, "title": self.title, "updated": self.updated, "running": self.turn is not None,
                "project": self.project, "agents": agents, "status": self.status(agents)}


class _Turn:
    """A chat's ``claude -p`` process, open across replies.

    A reader for its output, a sender for the page, and a watcher for
    permission questions, all for as long as the process runs.  ``active``
    says a reply is being written: from a message going in (or Claude Code
    starting a reply of its own, after an agent finished) to its ``result``.
    ``tasks`` follows the agents and background commands Claude Code reports,
    so the process is only closed when nothing is running in it.
    """

    def __init__(
        self, manager: "ClaudeManager", chat: _Chat, process: Any, kill: Callable[[Any], None],
        signature: tuple[Any, ...] = (), *, active: bool = False, permit: bool = True,
        run: LiveRun | None = None,
    ) -> None:
        self.manager = manager
        #: What the Map space draws: the job being worked on, from a message going in until
        #: its reply ended and every agent it started finished.
        self.run = run
        #: The process's total cost so far (Claude Code's total_cost_usd adds up per process).
        self.cost_total = 0.0
        self.chat = chat
        self.process = process
        self._kill = kill
        #: What it was started with (model, effort, prompt...): different values need a new process.
        self.signature = signature
        #: Whether it has the permission pop-up tool (a rule added later still reaches it).
        self.permit = permit
        #: Ended on purpose: a reply it was writing counts as stopped, not failed.
        self.stopped = False
        #: Stop was pressed during the current reply: its end is an interrupt, not an error.
        self.interrupting = False
        self.closing = False
        self.active = active
        #: task id -> still running, from Claude Code's task_* lines.
        self.tasks: dict[str, bool] = {}
        self.last_output = time.monotonic()
        self.translator = Translator()
        self._pending: list[dict[str, Any]] = []
        self._eof = False
        self._ended = False
        self._wake = threading.Condition()
        self._stdin_lock = threading.Lock()
        self._stderr: list[bytes] = []
        self._stderr_reader = threading.Thread(target=self._read_stderr, name="VaultNotes-claude-err", daemon=True)
        self._stderr_reader.start()
        threading.Thread(target=self._read_stdout, name="VaultNotes-claude-read", daemon=True).start()
        threading.Thread(target=self._send_loop, name="VaultNotes-claude-send", daemon=True).start()
        threading.Thread(target=self._watch_asks, name="VaultNotes-claude-permit", daemon=True).start()

    # -- state ---------------------------------------------------------
    def alive(self) -> bool:
        """Whether a message written now would reach Claude Code."""
        if self._eof or self.closing or self.stopped:
            return False
        poll = getattr(self.process, "poll", None)
        try:
            return poll is None or poll() is None
        except Exception:  # noqa: BLE001
            return False

    def running_tasks(self) -> int:
        with self._wake:
            return sum(1 for running in self.tasks.values() if running)

    def idle_for(self) -> float | None:
        """Seconds since its last output while nothing runs in it; None while something does."""
        with self._wake:
            if self.active or any(self.tasks.values()):
                return None
            return time.monotonic() - self.last_output

    def begin(self) -> None:
        """A message is about to go in: a reply starts now."""
        with self._wake:
            self.active = True
            self.interrupting = False
            self.translator.begin()

    def abandon(self) -> None:
        """The message could not go in after all: no reply is coming."""
        with self._wake:
            self.active = False

    def write(self, data: bytes) -> bool:
        """Write one line to the process; False when it cannot take it any more."""
        try:
            with self._stdin_lock:
                self.process.stdin.write(data)
                flush = getattr(self.process.stdin, "flush", None)
                if flush is not None:
                    flush()
            return True
        except Exception:  # noqa: BLE001 - a closed pipe: the reader reports why
            return False

    # -- ending --------------------------------------------------------
    def interrupt(self, grace: float = STOP_GRACE_SECONDS) -> None:
        """Stop the reply being written; the process stays open for the next message.

        Claude Code ends the reply itself, and stops the agents running in the
        process too (it reports them as ``killed``).  When it has not ended the
        reply within ``grace`` seconds, or the interrupt cannot be written, the
        process is ended.
        """
        with self._wake:
            if not self.active:
                return
            self.interrupting = True
        if not self.write(interrupt_line("stop-" + secrets.token_hex(6))):
            self.kill()
            return

        def fallback() -> None:
            deadline = time.monotonic() + grace
            while time.monotonic() < deadline:
                with self._wake:
                    if self._eof or not (self.active and self.interrupting):
                        return
                time.sleep(0.05)
            self.kill()

        threading.Thread(target=fallback, name="VaultNotes-claude-stop", daemon=True).start()

    def kill(self) -> None:
        """End the process and everything it started, agents included."""
        self.stopped = True
        try:
            self._kill(self.process)
        except Exception:  # noqa: BLE001 - it may have exited already
            pass

    def close(self, grace: float = CLOSE_GRACE_SECONDS) -> None:
        """Let an idle process end by itself (its stdin closes); end it if it lingers."""
        if self.closing:
            return
        self.closing = True
        try:
            with self._stdin_lock:
                self.process.stdin.close()
        except Exception:  # noqa: BLE001
            pass

        def fallback() -> None:
            deadline = time.monotonic() + grace
            while time.monotonic() < deadline:
                if self._eof:
                    return
                time.sleep(0.1)
            self.kill()

        threading.Thread(target=fallback, name="VaultNotes-claude-close", daemon=True).start()

    # -- threads -------------------------------------------------------
    def _watch_asks(self) -> None:
        """Hand each permission question to the manager while the process runs; close it once idle."""
        while True:
            with self._wake:
                if self._ended:
                    return
            try:
                self.manager._check_asks(self.chat)
            except Exception:  # noqa: BLE001 - a bad question file must never end the reply
                pass
            idle = self.idle_for()
            if idle is not None and idle >= self.manager.live_idle and not self.closing and not self._eof:
                self.close()
            time.sleep(claude_permit.POLL_SECONDS)

    def _push(self, event: dict[str, Any]) -> None:
        with self._wake:
            self._pending.append(event)
            self._wake.notify()

    def _read_stderr(self) -> None:
        try:
            for line in self.process.stderr:
                self._stderr.append(line)
                del self._stderr[:-20]
        except Exception:  # noqa: BLE001 - a closed pipe ends it
            pass

    def _track(self, obj: dict[str, Any]) -> None:
        """Follow the agents and background commands Claude Code reports (call under ``_wake``)."""
        subtype, task_id = obj.get("subtype"), obj.get("task_id")
        if not isinstance(task_id, str) or not task_id or len(task_id) > 100:
            return
        status = obj.get("status")
        if subtype == "task_updated" and isinstance(obj.get("patch"), dict):
            status = obj["patch"].get("status")
        if subtype == "task_started":
            self.tasks[task_id] = True
        elif subtype == "task_progress":
            self.tasks.setdefault(task_id, True)  # one that already ended stays ended
        if isinstance(status, str) and status.lower() in TASK_ENDED:
            self.tasks[task_id] = False
        if len(self.tasks) > 200:  # a long session: forget the ones that ended
            self.tasks = {t: running for t, running in self.tasks.items() if running}

    @staticmethod
    def _starts_reply(obj: dict[str, Any]) -> bool:
        """Whether this line, while no reply runs, is Claude Code starting one of its own."""
        if obj.get("parent_tool_use_id"):
            return False
        kind = obj.get("type")
        if kind == "system":
            return obj.get("subtype") == "init"
        return kind in ("assistant", "stream_event")

    def _line(self, obj: dict[str, Any]) -> None:
        started = False
        with self._wake:
            self.last_output = time.monotonic()
            if obj.get("type") == "system" and str(obj.get("subtype", "")).startswith("task_"):
                self._track(obj)
            if not self.active and self._starts_reply(obj):
                self.active, self.interrupting, started = True, False, True
                self.translator.begin()
            waiting = self.active
        if started:
            self.manager._map_auto(self)  # before this line is fed: it is the new reply's first
            self._push({"kind": "turn_start", "auto": True})
        if self.run is not None:
            self.manager._map_feed(self.run, obj, self)
        if obj.get("type") == "result" and isinstance(obj.get("total_cost_usd"), (int, float)):
            self.cost_total = float(obj["total_cost_usd"])  # after the run took its share
        if obj.get("type") == "result" and not waiting:
            return  # no reply is waiting for it
        for event in self.translator.feed(obj):
            if event["kind"] == "done":
                with self._wake:
                    self.active = False
                    interrupted, self.interrupting = self.interrupting, False
                if interrupted:
                    # Stopped on purpose; the process lives on for the next message.
                    event = {**event, "ok": True, "error": None, "interrupted": True}
            self._push(event)

    def _read_stdout(self) -> None:
        try:
            for raw in self.process.stdout:
                try:
                    obj = json.loads(raw.decode("utf-8", errors="replace"))
                except ValueError:
                    continue
                if isinstance(obj, dict):
                    self._line(obj)
        except Exception:  # noqa: BLE001 - a broken pipe ends the process
            pass
        code = None
        try:
            code = self.process.wait()
        except Exception:  # noqa: BLE001
            pass
        with self._wake:
            self._eof = True
            replying, self.active = self.active, False
            gone = [task_id for task_id, running in self.tasks.items() if running]
            for task_id in gone:
                self.tasks[task_id] = False
        # Only ids and counts: never the message, the reply or Claude's stderr.
        log.info("Claude process ended (chat %s, exit code %s, mid-reply %s, agents still running %d, stopped %s)",
                 self.chat.id[:8], code, replying, len(gone), self.stopped)
        if replying and not self.translator.finished:
            if self.stopped or self.interrupting:
                self._push({"kind": "done", "ok": True, "error": None, "denials": [], "cost": None, "ms": None,
                            "stopped": True})
            else:
                self._stderr_reader.join(2)  # the last words of a dying process
                tail = b"".join(self._stderr).decode("utf-8", errors="replace").strip()
                reason = _one_line(tail, 400) if tail else f"Claude Code ended unexpectedly (exit code {code})."
                self._push({"kind": "done", "ok": False, "error": reason, "denials": [], "cost": None, "ms": None})
        if gone:
            self._push({"kind": "agents_gone"})  # the page marks the agents it shows as stopped
        with self._wake:
            self._ended = True
            self._wake.notify()

    def _send_loop(self) -> None:
        while True:
            with self._wake:
                while not self._pending and not self._ended:
                    self._wake.wait()
                ended = self._ended
            if not ended:
                time.sleep(FLUSH_SECONDS)  # let the rest of this burst arrive
            with self._wake:
                batch, self._pending = self._pending, []
                ended = self._ended
            merged: list[dict[str, Any]] = []
            agents: dict[str, int] = {}  # agent id -> its event in `merged`
            for event in batch:
                if event["kind"] == "text" and merged and merged[-1]["kind"] == "text":
                    merged[-1] = {"kind": "text", "text": merged[-1]["text"] + event["text"]}
                elif event["kind"] == "agent" and event["id"] in agents:
                    # A burst of progress for one agent: the page only needs the latest.
                    at = agents[event["id"]]
                    merged[at] = {**merged[at], **event}
                else:
                    if event["kind"] == "agent":
                        agents[event["id"]] = len(merged)
                    merged.append(event)
            for event in merged:
                finished = event["kind"] == "done"
                if finished:
                    event = self.manager._turn_done(self, event)
                    if self.run is not None:
                        self.manager._map_finish(self.run, self.chat, self)
                elif event["kind"] == "turn_start":
                    self.manager._turn_begin(self)
                self.manager._emit("claude_event", {"chat": self.chat.id, **event})
                if event["kind"] == "tool_result":
                    # The queue hook runs before the result is printed.
                    self.manager._report_delivered(self.chat)
                if finished:
                    # After the page has the reply: saving waits for the call lock.
                    self.manager._changed()
                    self.manager._after_turn(self.chat, event)
            if ended and not self._pending:
                break
        self.manager._live_ended(self)


def _popen(argv: list[str], cwd: str, env: dict[str, str]) -> Any:
    return subprocess.Popen(
        argv, cwd=cwd, env=env,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _open_console(argv: list[str], cwd: str, env: dict[str, str]) -> Any:
    """Start ``argv`` in a new console window the user types in; the app does not read it."""
    if sys.platform != "win32":
        raise OSError("A terminal window can only be opened on Windows.")
    return subprocess.Popen(argv, cwd=cwd, env=env, creationflags=subprocess.CREATE_NEW_CONSOLE)


def _kill_tree(process: Any) -> None:
    """End Claude Code and anything it started (a command it was running)."""
    if sys.platform == "win32":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                capture_output=True, timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return
        except Exception:  # noqa: BLE001 - fall back to ending just the process
            pass
    process.kill()


def default_queue_root() -> Path:
    """``%LOCALAPPDATA%\\VaultNotes\\claude-queue``: on this PC only, never backed up."""
    base = os.environ.get("LOCALAPPDATA")
    return (Path(base) if base else Path.home() / ".vaultnotes") / "VaultNotes" / "claude-queue"


def default_permit_root() -> Path:
    """``%LOCALAPPDATA%\\VaultNotes\\claude-permit``: questions waiting for the pop-up."""
    base = os.environ.get("LOCALAPPDATA")
    return (Path(base) if base else Path.home() / ".vaultnotes") / "VaultNotes" / "claude-permit"


class ClaudeManager:
    """The Claude space's chats, at most :data:`MAX_RUNNING` replying at once."""

    def __init__(
        self,
        emit: Emit,
        on_change: Callable[[], None] | None = None,
        *,
        spawn: Spawn | None = None,
        find: Callable[[], str | None] | None = None,
        kill: Callable[[Any], None] | None = None,
        console: Spawn | None = None,
        queue_root: Path | None = None,
        permit_root: Path | None = None,
        permit_timeout: float = PERMIT_TIMEOUT_SECONDS,
        settings_root: Path | None = None,
        live_idle: float = LIVE_IDLE_SECONDS,
        stop_grace: float = STOP_GRACE_SECONDS,
        max_live: int = MAX_LIVE,
        on_map: Callable[[dict[str, Any]], None] | None = None,
        map_book: Book | None = None,
        paste_root: Path | None = None,
        run_log: RunLog | None = None,
    ) -> None:
        self._emit = emit
        #: How long an idle chat process stays open, how long Stop waits, how many stay open.
        self.live_idle = live_idle
        self.stop_grace = stop_grace
        self.max_live = max_live
        #: The History space: every finished reply (numbers only, see :mod:`vaultnotes.claude_runs`).
        self.run_log = run_log or RunLog()
        #: Pictures pasted in the composer (see :mod:`vaultnotes.claude_paste`); Claude reads them without a pop-up.
        self.paste_root = paste_root or default_paste_root()
        #: The Map space: told about each running reply (see :mod:`vaultnotes.claude_map`).
        self._on_map = on_map
        self.book = map_book or Book()
        self._map_lock = threading.Lock()
        self._runs: dict[str, LiveRun] = {}
        self._recent: list[dict[str, Any]] = []
        #: One folder per chat holds its queued messages (see :mod:`vaultnotes.claude_queue`).
        self.queue_root = queue_root or default_queue_root()
        #: One folder per chat holds its permission questions (see :mod:`vaultnotes.claude_permit`).
        self.permit_root = permit_root or default_permit_root()
        #: One ``--settings`` file per chat (allowed rules, queue hook), next to the queue folders.
        self.settings_root = settings_root or self.queue_root.parent / "claude-settings"
        self.permit_timeout = permit_timeout
        #: Pop-ups nobody answered in time, oldest first: ask id -> what the "Missed" list shows.
        #: Kept in memory only (they name tool input, which may hold PHI).
        self.missed: dict[str, dict[str, Any]] = {}
        #: "Always allow" rules: passed to every turn, kept in settings.json by the Api.
        self.always: set[str] = set()
        self._on_change = on_change
        self._spawn = spawn or _popen
        self._console = console or _open_console
        self._find = find or find_claude
        self._kill = kill or _kill_tree
        self._lock = threading.Lock()
        self._chats: dict[str, _Chat] = {}
        self._projects: dict[str, _Project] = {}
        #: Where the running chats were started, for :meth:`allow` and history.
        self.cwd: Path | None = None
        self.encrypted_dir: Path | None = None
        #: Model and effort every new turn runs with (the page's dropdowns).
        self.model = DEFAULT_MODEL
        self.effort = DEFAULT_EFFORT

    # -- model and effort ----------------------------------------------
    def choice(self) -> dict[str, Any]:
        """What the dropdowns show: the picked values and every option."""
        return {
            "model": self.model,
            "effort": self.effort,
            "models": [{"id": value, "label": label} for value, label in MODELS],
            "efforts": list(EFFORTS),
        }

    def set_choice(self, model: Any, effort: Any) -> None:
        """Use ``model`` and ``effort`` from the next message on (a running reply keeps its own)."""
        self.model, self.effort = clean_choice(model, effort)

    def load_choice(self, stored: Any) -> None:
        """The saved pick, or the defaults when it is missing or damaged."""
        data = stored if isinstance(stored, dict) else {}
        try:
            self.set_choice(data.get("model"), data.get("effort"))
        except ClaudeError:
            self.model, self.effort = DEFAULT_MODEL, DEFAULT_EFFORT

    # -- the saved list ------------------------------------------------
    def load(self, stored: Any) -> None:
        chats: dict[str, _Chat] = {}
        for item in stored if isinstance(stored, list) else []:
            if not isinstance(item, dict):
                continue
            chat_id, session = item.get("id"), item.get("session")
            if not isinstance(chat_id, str) or not CHAT_ID_RE.match(chat_id):
                continue
            if not isinstance(session, str) or not SESSION_ID_RE.match(session):
                continue
            title = item.get("title") if isinstance(item.get("title"), str) else ""
            updated = item.get("updated") if isinstance(item.get("updated"), str) else ""
            project = item.get("project")
            project = project if isinstance(project, str) and CHAT_ID_RE.match(project) else None
            outcome = item.get("outcome") if item.get("outcome") in OUTCOMES else None
            if outcome == "denied":
                outcome = "replied"  # its Allow cards were in memory only
            context = item.get("context") if isinstance(item.get("context"), str) else ""
            thread = item.get("thread") if isinstance(item.get("thread"), str) else ""
            chats[chat_id] = _Chat(chat_id, clean_title(title) or "Chat", session, updated[:40], project,
                                   outcome, item.get("unseen") is True, context[:MAX_CONTEXT_LENGTH],
                                   thread[:MAX_THREAD_KEY])
        with self._lock:
            self._chats = chats
            self._drop_orphans()

    def dump(self) -> list[dict[str, Any]]:
        with self._lock:
            kept = [c for c in self._chats.values() if c.session_id]
        kept.sort(key=lambda c: c.updated, reverse=True)
        return [
            {"id": c.id, "session": c.session_id, "title": c.title, "updated": c.updated,
             **({"project": c.project} if c.project else {}),
             **({"outcome": c.outcome} if c.outcome else {}),
             **({"unseen": True} if c.unseen else {}),
             **({"context": c.context} if c.context else {}),
             **({"thread": c.thread} if c.thread else {})}
            for c in kept[:MAX_CHATS_KEPT]
        ]

    # -- projects ------------------------------------------------------
    def _drop_orphans(self) -> None:
        """A chat whose project is gone is an ordinary chat (call under the lock)."""
        for chat in self._chats.values():
            if chat.project and chat.project not in self._projects:
                chat.project = None

    def load_projects(self, stored: Any) -> None:
        projects: dict[str, _Project] = {}
        for item in stored if isinstance(stored, list) else []:
            if not isinstance(item, dict) or len(projects) >= MAX_PROJECTS:
                continue
            project_id = item.get("id")
            if not isinstance(project_id, str) or not CHAT_ID_RE.match(project_id):
                continue
            name = clean_project_name(item.get("name"))
            if not name:
                continue
            updated = item.get("updated") if isinstance(item.get("updated"), str) else ""
            projects[project_id] = _Project(project_id, name, clean_instructions(item.get("instructions")),
                                            updated[:40])
        with self._lock:
            self._projects = projects
            self._drop_orphans()

    def dump_projects(self) -> list[dict[str, Any]]:
        with self._lock:
            return [p.saved() for p in sorted(self._projects.values(), key=lambda p: p.name.lower())]

    def projects(self) -> list[dict[str, Any]]:
        """What the page lists: each project, with how many chats it holds."""
        with self._lock:
            counts: dict[str, int] = {}
            for chat in self._chats.values():
                if chat.project:
                    counts[chat.project] = counts.get(chat.project, 0) + 1
            rows = [{**p.saved(), "chats": counts.get(p.id, 0)} for p in self._projects.values()]
        return sorted(rows, key=lambda r: r["name"].lower())

    def save_project(self, project_id: Any, name: Any, instructions: Any) -> dict[str, Any]:
        """Create a project (``project_id`` None) or change one; the next message uses it."""
        clean_name = clean_project_name(name)
        if not clean_name:
            raise ClaudeError("invalid_input", "Give the project a name.")
        if isinstance(instructions, str) and len(instructions) > MAX_INSTRUCTIONS_LENGTH:
            raise ClaudeError("invalid_input", f"Instructions can be up to {MAX_INSTRUCTIONS_LENGTH:,} characters.")
        if instructions is not None and not isinstance(instructions, str):
            raise ClaudeError("invalid_input", "The instructions must be text.")
        with self._lock:
            if project_id is None:
                if len(self._projects) >= MAX_PROJECTS:
                    raise ClaudeError("too_many", f"Up to {MAX_PROJECTS} projects can be kept.")
                project = _Project(secrets.token_hex(16), clean_name)
                self._projects[project.id] = project
            else:
                project = self._projects.get(project_id) if isinstance(project_id, str) else None
                if project is None:
                    raise ClaudeError("not_found", "That project is not in the list any more.")
            project.name = clean_name
            project.instructions = clean_instructions(instructions)
            project.updated = _now()
            saved = project.saved()
        self._changed()
        return saved

    def delete_project(self, project_id: Any) -> None:
        """Remove a project; its chats stay, as ordinary chats."""
        with self._lock:
            if not isinstance(project_id, str) or self._projects.pop(project_id, None) is None:
                raise ClaudeError("not_found", "That project is not in the list any more.")
            self._drop_orphans()
        self._changed()

    def clear_project(self, project_id: Any) -> int:
        """Take a project's finished chats off the list; returns how many went.

        Finished: not replying, nothing queued, not waiting on a pop-up and not failed
        (those still need the user).  Claude Code's own history files are left alone,
        like :meth:`forget`.  Juno opens a Support chat per Slack request, ~40 a day.
        """
        with self._lock:
            if not isinstance(project_id, str) or project_id not in self._projects:
                raise ClaudeError("not_found", "That project is not in the list any more.")
            ids = [c.id for c in self._chats.values()
                   if c.project == project_id and c.turn is None and not c.queued
                   and c.status() in ("idle", "posted", "reply")]
        for chat_id in ids:
            try:
                self.forget(chat_id)
            except ClaudeError:  # it went in the meantime
                pass
        return len(ids)

    def _prompt(self, chat: _Chat | None, notes_root: Path, encrypted_dir: Path, phi_notes: bool) -> str:
        prompt = system_prompt(notes_root, encrypted_dir, phi_notes)
        project = self._projects.get(chat.project) if chat is not None and chat.project else None
        if project is not None:
            prompt += project_prompt(project.name, project.instructions)
        if chat is not None and chat.context:
            prompt += context_prompt(chat.context)
        return prompt

    def _changed(self) -> None:
        if self._on_change:
            try:
                self._on_change()
            except Exception:  # noqa: BLE001 - saving the list must never break a reply
                pass

    def available(self) -> bool:
        return self._find() is not None

    def chats(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = [c.public() for c in self._chats.values()]
        return sorted(rows, key=lambda r: r["updated"], reverse=True)

    def thread_chat(self, thread: str) -> str | None:
        """The chat carrying this inbox thread (the newest, if several), or None."""
        if not thread:
            return None
        with self._lock:
            found = [c for c in self._chats.values() if c.thread == thread]
        return max(found, key=lambda c: c.updated).id if found else None

    def _chat(self, chat_id: Any) -> _Chat:
        with self._lock:
            chat = self._chats.get(chat_id) if isinstance(chat_id, str) else None
        if chat is None:
            raise ClaudeError("not_found", "That chat is not in the list any more.")
        return chat

    # -- talking -------------------------------------------------------
    def send(
        self,
        chat_id: Any,
        text: Any,
        *,
        cwd: Path,
        encrypted_dir: Path,
        notes_root: Path,
        phi_notes: bool = False,
        project_id: Any = None,
        context: str = "",
        thread: str = "",
    ) -> dict[str, Any]:
        """Send a message in a chat (``None`` starts a new one) and start the reply.

        ``project_id`` puts a new chat in that project; a chat that already
        exists keeps the project it has.  ``context`` (inbox requests only) is
        kept with the chat and added to its system prompt on every turn; a
        follow-up's context replaces the earlier one (new asker, new message
        ids).  ``thread`` (inbox requests only) marks a new chat as that
        conversation's, so :meth:`thread_chat` finds it.  A slash command that needs Claude Code's own screen (:data:`TERMINAL_COMMANDS`)
        opens a terminal window instead and returns ``{"terminal": command}``;
        the chat is left as it was.
        """
        if chat_id is not None and not isinstance(chat_id, str):
            raise ClaudeError("not_found", "That chat is not in the list any more.")
        if not isinstance(text, str) or not text.strip():
            raise ClaudeError("invalid_input", "Write a message first.")
        if len(text) > MAX_PROMPT_LENGTH:
            raise ClaudeError("invalid_input", "That message is too long.")
        if not isinstance(context, str) or len(context) > MAX_CONTEXT_LENGTH:
            raise ClaudeError("invalid_input", "That request's context is too long.")
        if not isinstance(thread, str) or len(thread) > MAX_THREAD_KEY:
            raise ClaudeError("invalid_input", "That request's thread key is too long.")
        exe = self._find()
        if not exe:
            raise ClaudeError("no_claude", "Claude Code was not found on this PC. Install it, then try again.")
        if not cwd.is_dir():
            raise ClaudeError("no_folder", "The notes folder could not be found.")
        if chat_id is None and project_id is not None:
            with self._lock:
                if not isinstance(project_id, str) or project_id not in self._projects:
                    raise ClaudeError("not_found", "That project is not in the list any more.")
        command = terminal_command(text)
        if command is not None:
            return self._open_terminal(exe, command, cwd, encrypted_dir, notes_root, phi_notes)
        self.cwd, self.encrypted_dir = cwd, encrypted_dir
        with self._lock:
            chat = self._chats.get(chat_id) if chat_id is not None else None
            if chat_id is not None and chat is None:
                raise ClaudeError("not_found", "That chat is not in the list any more.")
            if chat is None and project_id is not None and project_id not in self._projects:
                raise ClaudeError("not_found", "That project is not in the list any more.")
            if chat is not None and chat.turn is not None:
                raise ClaudeError("busy", "Claude is still replying in this chat.")
            if sum(1 for c in self._chats.values() if c.turn is not None) >= MAX_RUNNING:
                raise ClaudeError("too_many", f"Up to {MAX_RUNNING} replies can run at once. Wait for one to finish.")
            if chat is None:
                chat = _Chat(secrets.token_hex(16), clean_title(text) or "Chat", project=project_id,
                             context=context.strip(), thread=thread.strip())
                self._chats[chat.id] = chat
            elif context.strip():
                chat.context = context.strip()  # a follow-up: its asker and ids win
            chat.denials = {}
            chat.opts = {"cwd": cwd, "encrypted_dir": encrypted_dir, "notes_root": notes_root,
                         "phi_notes": phi_notes}
            prompt = self._prompt(chat, notes_root, encrypted_dir, phi_notes)
            live = chat.live if chat.live is not None and chat.live.alive() else None
            if live is not None and live.signature != self._signature(chat, prompt, live.permit):
                if not live.running_tasks():
                    live.close()  # a new model, effort or prompt: a new process picks it up
                    live = None
                # else agents are working in it: the new pick waits for the next process
            if live is None or not self._continue(chat, live, text):
                self._start_process(chat, exe, cwd, encrypted_dir, prompt, text)
        self._changed()
        return {"chat": chat.public()}

    def _signature(self, chat: _Chat, prompt: str, permit: bool) -> tuple[Any, ...]:
        """What a chat process is started with that a later message may change.

        Rules the user allows reach a process that has the pop-up tool through
        :meth:`_auto_answer`; only without it are they fixed when it starts.
        """
        rules: tuple[Any, ...] = () if permit else (frozenset(chat.allowed | self.always),)
        return (self.model, self.effort, prompt, *rules)

    def _continue(self, chat: _Chat, live: _Turn, text: str) -> bool:
        """Send ``text`` into the chat's open process (call under the lock); False when it cannot take it."""
        live.begin()
        chat.turn = live
        if live.run is not None and live.run.ended is None:
            self._map_finish(live.run, chat)  # a new ask: the last job leaves the Map
        live.run = self._map_new(chat, text, live.cost_total)
        if live.write(user_line(text)):
            chat.updated = _now()
            self._map_pulse(live.run, force=True)
            return True
        live.abandon()  # it is ending: a new process takes the message
        chat.turn = None
        return False

    def _start_process(
        self, chat: _Chat, exe: str, cwd: Path, encrypted_dir: Path, prompt: str, text: str,
    ) -> None:
        """A new process for the chat, resuming its session, with ``text`` as its first message."""
        chat.asks, chat.seen_asks, chat.refused = {}, set(), set()
        permit_folder: Path | None = self._permit_folder(chat)
        claude_permit.clear(permit_folder)  # nothing left from an earlier process
        try:
            permit_folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            permit_folder = None  # no pop-up: refusals come back as cards
        args = dict(
            # Folder and prefix rules stay here: only _auto_answer matches them.
            session_id=chat.session_id,
            allowed=chat.allowed | {rule for rule in self.always if not is_wide_rule(rule)},
            denied=deny_rules(encrypted_dir), prompt=prompt,
            model=self.model, effort=self.effort, queue_folder=self._queue_folder(chat),
            permit_folder=permit_folder, permit_timeout=self.permit_timeout,
        )
        try:
            argv = build_args(exe, settings_file=self._settings_file(chat), **args)
        except OSError:
            argv = build_args(exe, **args)  # rules back on the command line; fine while short
        self._make_room(chat)
        permit = permit_folder is not None
        self._start(chat, argv, str(cwd), text, self._signature(chat, prompt, permit), permit)

    def _make_room(self, chat: _Chat) -> None:
        """With :attr:`max_live` processes open, close the ones idle the longest (call under the lock).

        One with a reply or an agent running is never closed to make room.
        """
        lives = [c.live for c in self._chats.values() if c is not chat and c.live is not None and c.live.alive()]
        extra = len(lives) - self.max_live + 1
        if extra <= 0:
            return
        idle = [(seconds, live) for live in lives if (seconds := live.idle_for()) is not None]
        idle.sort(key=lambda pair: pair[0], reverse=True)
        for _, live in idle[:extra]:
            live.close()

    def _open_terminal(
        self, exe: str, command: str, cwd: Path, encrypted_dir: Path, notes_root: Path, phi_notes: bool,
    ) -> dict[str, Any]:
        argv = build_terminal_args(
            exe, command=command, denied=deny_rules(encrypted_dir),
            prompt=system_prompt(notes_root, encrypted_dir, phi_notes),
            model=self.model, effort=self.effort,
        )
        try:
            self._console(argv, str(cwd), dict(os.environ))
        except Exception as exc:  # noqa: BLE001
            raise ClaudeError(
                "start_failed", f"A terminal window for {command.split()[0]} could not be opened ({type(exc).__name__})."
            ) from exc
        return {"terminal": command}

    def _start(
        self, chat: _Chat, argv: list[str], cwd: str, text: str, signature: tuple[Any, ...] = (),
        permit: bool = True,
    ) -> _Chat:
        env = dict(os.environ)
        # Claude Code must wait for the pop-up longer than the pop-up waits for the user.
        # Its default is far longer already; only a lower value the user set is raised.
        needed = int((self.permit_timeout + 120) * 1000)
        current = env.get("MCP_TOOL_TIMEOUT", "")
        if current.isdigit() and int(current) < needed:
            env["MCP_TOOL_TIMEOUT"] = str(needed)
        try:
            process = self._spawn(argv, cwd, env)
            log.info("Claude process started (chat %s, resuming %s)", chat.id[:8], chat.session_id is not None)
        except Exception as exc:  # noqa: BLE001
            log.error("Claude Code could not be started (chat %s): %s", chat.id[:8], type(exc).__name__)
            if chat.session_id is None:
                self._chats.pop(chat.id, None)
            raise ClaudeError("start_failed", f"Claude Code could not be started ({type(exc).__name__}).") from exc
        # The first message, before the readers start; stdin stays open for the next ones.
        try:
            process.stdin.write(user_line(text))
            process.stdin.flush()
        except Exception:  # noqa: BLE001 - the reader reports why the process ended
            pass
        run = self._map_new(chat, text)
        live = _Turn(self, chat, process, self._kill, signature, active=True, permit=permit, run=run)
        chat.updated = _now()
        chat.live = chat.turn = live
        self._map_pulse(run, force=True)
        return chat

    def _turn_begin(self, live: _Turn) -> None:
        """Claude Code started a reply of its own (an agent finished): the chat is replying."""
        with self._lock:
            chat = live.chat
            if chat.live is live and chat.turn is None:
                chat.turn = live
                chat.updated = _now()

    def _live_ended(self, live: _Turn) -> None:
        """A chat's process exited: questions still open have nobody waiting for them any more."""
        chat = live.chat
        if live.run is not None and live.run.ended is None:
            self._map_finish(live.run, chat)  # its agents went with it
        with self._lock:
            if chat.turn is live:
                chat.turn = None
            if chat.live is not live:
                return  # a newer process took over: the open questions are its own
            chat.live = None
            asks_gone = list(chat.asks)
            chat.asks, chat.seen_asks = {}, set()
            claude_permit.clear(self._permit_folder(chat))
        if asks_gone:
            self._emit("claude_event", {"chat": chat.id, "kind": "permission_done", "ids": asks_gone,
                                        "choice": "gone"})

    def _turn_done(self, turn: _Turn, event: dict[str, Any]) -> dict[str, Any]:
        """The reply ended: keep the session, and turn raw denials into cards.

        Pop-ups still open stay: the reply is over, so they are questions from
        agents still running in the process.  They go when the process ends.
        """
        chat = turn.chat
        with self._lock:
            if turn.translator.session_id:
                chat.session_id = turn.translator.session_id
            chat.updated = _now()
            if chat.turn is turn:
                chat.turn = None
            refused, chat.refused = chat.refused, set()
            hooked, turn.translator.hook_blocked = turn.translator.hook_blocked, set()
            cards, hook_blocked = [], []
            for item in event.get("denials", []):
                if item["tool_use_id"] in refused:
                    continue  # the user already said no in the pop-up
                if item["tool_use_id"] in hooked:
                    # A hook said no: an "Allow" would only resend the same call into the same hook.
                    hook_blocked.append(str(item.get("tool_name", ""))[:60])
                    continue
                chat.denials[item["tool_use_id"]] = item
                name = str(item.get("tool_name", ""))[:60]
                cards.append({
                    "id": item["tool_use_id"], "tool": name,
                    "summary": summarize_tool(name, item.get("tool_input")),
                    "exact": allow_rule(item, "exact", self.encrypted_dir) is not None,
                })
            if event.get("stopped"):
                chat.outcome = "stopped"
            elif not event.get("ok"):
                chat.outcome = "failed"
            elif cards:
                chat.outcome = "denied"
            elif turn.translator.posted:
                chat.outcome = "posted"
            else:
                chat.outcome = "replied"
            # The user stopped it, so they know; anything else waits to be opened.
            chat.unseen = chat.outcome != "stopped"
            gone = chat.session_id is None
            if gone:
                self._chats.pop(chat.id, None)  # it never got going: the page keeps its draft
        if gone and turn.alive():
            turn.kill()
        return {**event, "denials": cards, "gone": gone, "asks_gone": [], "hook_blocked": hook_blocked}

    # -- the Map space -----------------------------------------------
    def _map_status(self, run: LiveRun) -> str:
        chat = self._chats.get(run.chat)
        return chat.status() if chat is not None and chat.turn is not None else "working"

    def _map_new(self, chat: _Chat, text: Any, cost_base: float = 0.0) -> LiveRun:
        """A new job in ``chat``: the Map draws it from now on."""
        project = self._projects.get(chat.project) if chat.project else None
        run = LiveRun(chat.id, chat.title, project.name if project else None, text, self.book,
                      cost_base=cost_base)
        with self._map_lock:
            self._runs[chat.id] = run
        return run

    def _map_auto(self, live: _Turn) -> None:
        """Claude Code started a reply of its own (an agent finished).

        The job its agents were working on goes on; after the job left the Map
        (the agents had all ended), a new one starts with the same asker.
        """
        before = live.run
        if before is not None and before.ended is None:
            with self._map_lock:
                before.waiting = False
            self._map_pulse(before, force=True)
            return
        live.run = self._map_new(live.chat, None, live.cost_total)
        if before is not None:
            live.run.origin = dict(before.origin)
        self._map_pulse(live.run, force=True)

    def _map_feed(self, run: LiveRun, obj: Any, live: _Turn | None = None) -> None:
        if run.ended is not None:
            return  # the job left the Map; later lines belong to no job
        with self._map_lock:
            changed = run.feed(obj)
        if changed:
            self._map_pulse(run)
        if run.waiting and live is not None and not live.active and not live.running_tasks():
            # The last agent ended.  Claude usually answers it at once, which goes on
            # with this job (_map_auto); give it a moment before the job leaves the Map.
            timer = threading.Timer(MAP_GRACE_SECONDS, self._map_settle, (run, live))
            timer.daemon = True
            timer.start()

    def _map_settle(self, run: LiveRun, live: _Turn) -> None:
        if run.ended is None and run.waiting and not live.active and not live.running_tasks():
            self._map_finish(run, live.chat)

    def _map_pulse(self, run: LiveRun, force: bool = False) -> None:
        """Tell the page about ``run``: at most every :data:`PULSE_SECONDS`, the last word always."""
        if self._on_map is None:
            return
        with self._map_lock:
            wait = run.last_pulse + PULSE_SECONDS - time.monotonic()
            if wait > 0 and not force:
                if not run.pulse_due:
                    run.pulse_due = True
                    timer = threading.Timer(wait, self._map_pulse, (run, True))
                    timer.daemon = True
                    timer.start()
                return
            run.pulse_due = False
            run.last_pulse = time.monotonic()
            snapshot = run.snapshot(self._map_status(run))
        try:
            self._on_map(snapshot)
        except Exception:  # noqa: BLE001 - the Map is a nicety; never break a reply over it
            pass

    def _map_finish(self, run: LiveRun, chat: _Chat, live: _Turn | None = None) -> None:
        """The reply ended.  With ``live`` and agents still running in it, the job waits for them."""
        if run.ended is not None:
            return
        if live is not None and live.alive() and live.running_tasks():
            with self._map_lock:
                run.waiting, run.tool = True, None
            self._map_pulse(run, force=True)
            return
        with self._map_lock:
            run.finish(chat.outcome or "failed")
            snapshot = run.snapshot()
            self._recent = ([{k: snapshot[k] for k in ("chat", "title", "project", "origin", "status", "cost",
                                                       "cost_exact", "elapsed_ms", "ended", "model")}]
                            + self._recent)[:RECENT]
        self.run_log.add(snapshot)
        self._map_pulse(run, force=True)

    def run_history(self, limit: int = MAX_READ) -> list[dict[str, Any]]:
        """The History space's rows, newest first, with each chat's title and project name as they are now.

        The log keeps no titles (they may hold PHI); a chat removed since shows no title.
        """
        rows = self.run_log.read(limit)
        with self._lock:
            names = {p.id: p.name for p in self._projects.values()}
            now = {c.id: (c.title, names.get(c.project or "")) for c in self._chats.values()}
        for row in rows:
            title, project = now.get(row["chat"], (None, row.get("project")))
            row["title"], row["project"] = title, project
        return rows

    def map_state(self) -> dict[str, Any]:
        """Everything the Map space draws: live runs, recent ones, today's totals."""
        now = time.time()
        with self._map_lock:
            for chat_id, run in list(self._runs.items()):
                if run.ended is not None and now - run.ended > MAP_LINGER_SECONDS:
                    del self._runs[chat_id]
            runs = [run.snapshot(self._map_status(run)) for run in self._runs.values()]
            recent = [dict(item) for item in self._recent]
        return {"runs": runs, "recent": recent, "today": self.book.today(), "now": int(now * 1000)}

    # -- permission pop-ups ------------------------------------------
    def _permit_folder(self, chat: _Chat) -> Path:
        return self.permit_root / chat.id

    def _auto_answer(self, chat: _Chat, request: dict[str, Any]) -> tuple[bool, str] | None:
        """An answer no pop-up is needed for, or None to ask the user.

        Anything naming the Encrypted vault is refused; anything a rule of this
        chat or an "Always allow" rule covers is allowed (a rule added while the
        reply runs only reaches Claude Code at the next turn, so it is matched here).
        """
        name, data = request.get("tool_name"), request.get("input")
        if not isinstance(name, str) or not TOOL_NAME_RE.match(name) or not isinstance(data, dict):
            return False, "VaultNotes could not read that request, so it was not allowed."
        if self.encrypted_dir is not None and names_folder(data, self.encrypted_dir, self.cwd):
            return False, "That touches the Encrypted vault, which is always off-limits (it holds PHI)."
        if name == "Read" and is_pasted(data.get("file_path"), self.paste_root):
            return True, ""  # a picture the user pasted in this app
        rules = chat.allowed | self.always
        if name in rules or request_rule(request, "exact", self.encrypted_dir) in rules:
            return True, ""
        if wide_covers(rules, request, self.encrypted_dir):
            return True, ""
        # Safe calls (reads, Juan's query tools, scratch writes) don't ask in any chat.  A Juno
        # chat (inbox request) has nobody to ask, so its Slack posts go too; Juan's chats ask.
        if juno_policy.auto_allow(name, data, cwd=self.cwd, posts=bool(chat.context)):
            return True, ""
        return None

    def _check_asks(self, chat: _Chat) -> None:
        """New questions from the permission tool: answer them, or show a pop-up."""
        folder = self._permit_folder(chat)
        shown, auto_refused = [], []
        with self._lock:
            for ask_id, request in claude_permit.pending(folder):
                if ask_id in chat.seen_asks:
                    continue
                chat.seen_asks.add(ask_id)
                auto = self._auto_answer(chat, request)
                if auto is not None:
                    allowed, message = auto
                    claude_permit.answer(folder, ask_id, allowed, message)
                    if not allowed:
                        if request.get("tool_use_id"):
                            chat.refused.add(request["tool_use_id"])
                        auto_refused.append((request, message))
                    continue
                chat.asks[ask_id] = request
                shown.append((ask_id, request))
            # The tool gave up (timed out: Claude was told no) and removed its file:
            # the pop-up has nobody waiting for it, so it must not block the others.
            expired = [ask_id for ask_id in chat.asks if not (folder / f"{ask_id}.ask").exists()]
            for ask_id in expired:
                self._remember_missed(chat, ask_id, chat.asks.pop(ask_id))
            missed = len(self.missed)
        if expired:
            self._emit("claude_event", {"chat": chat.id, "kind": "permission_done", "ids": expired,
                                        "choice": "timeout", "missed": missed})
        for request, message in auto_refused:
            name = str(request.get("tool_name", ""))[:60]
            self._emit("claude_event", {
                "chat": chat.id, "kind": "permission_auto", "tool": name,
                "summary": summarize_tool(name, request.get("input")), "message": message,
            })
        for ask_id, request in shown:
            self._emit("claude_event", self._ask_event(chat, ask_id, request))

    def _ask_event(self, chat: _Chat, ask_id: str, request: dict[str, Any]) -> dict[str, Any]:
        name = str(request.get("tool_name", ""))[:60]
        return {
            "chat": chat.id, "kind": "permission", "id": ask_id, "tool": name, "title": chat.title,
            "summary": summarize_tool(name, request.get("input")),
            "always": always_rule(request, self.encrypted_dir) is not None,
            "wide": (wide_rule(request, self.encrypted_dir) or (None, None))[1],
            "chat_rule": request_rule(request, "tool", self.encrypted_dir) is not None,
            "timeout": int(self.permit_timeout),
        }

    def waiting_asks(self) -> list[dict[str, Any]]:
        """Every pop-up still waiting (the page asks again after it reloads)."""
        with self._lock:
            return [self._ask_event(chat, ask_id, request)
                    for chat in self._chats.values() for ask_id, request in chat.asks.items()]

    # -- missed pop-ups (timed out) -------------------------------------
    def _remember_missed(self, chat: _Chat, ask_id: str, request: dict[str, Any]) -> None:
        """Keep a timed-out question so the user can still allow it later (call with the lock held)."""
        name = str(request.get("tool_name", ""))[:60]
        self.missed[ask_id] = {
            "id": ask_id, "chat": chat.id, "title": chat.title, "tool": name,
            "summary": summarize_tool(name, request.get("input")), "at": int(time.time() * 1000),
            "denial": {"tool_name": request.get("tool_name"), "tool_input": request.get("input"),
                       "tool_use_id": request.get("tool_use_id")},
        }
        while len(self.missed) > MAX_MISSED:
            self.missed.pop(next(iter(self.missed)))

    def missed_list(self) -> list[dict[str, Any]]:
        """Questions nobody answered in time, newest first (chats since removed are dropped)."""
        with self._lock:
            for ask_id in [a for a, m in self.missed.items() if m["chat"] not in self._chats]:
                self.missed.pop(ask_id, None)
            return [{k: v for k, v in m.items() if k != "denial"}
                    | {"title": self._chats[m["chat"]].title,
                       "running": self._chats[m["chat"]].turn is not None}
                    for m in reversed(self.missed.values())]

    def answer_missed(
        self, ask_id: Any, choice: Any, *, cwd: Path, encrypted_dir: Path, notes_root: Path,
        phi_notes: bool = False,
    ) -> dict[str, Any]:
        """``allow``: allow that exact use in its chat and ask Claude to redo it; ``dismiss``: forget it.

        A chat still replying gets the request as a queued message (the rule
        covers the retry at once); an idle chat gets it as its next message.
        """
        if choice not in ("allow", "dismiss"):
            raise ClaudeError("invalid_input", "Pick an answer.")
        with self._lock:
            item = self.missed.get(ask_id) if isinstance(ask_id, str) else None
            if item is None:
                raise ClaudeError("not_found", "That question is not in the list any more.")
            chat = self._chats.get(item["chat"])
            if chat is None:
                self.missed.pop(ask_id, None)
                raise ClaudeError("not_found", "That chat is not in the list any more.")
            if choice == "dismiss":
                self.missed.pop(ask_id, None)
                return {"missed": len(self.missed)}
            denial = item["denial"]
            rule = allow_rule(denial, "exact", encrypted_dir) or allow_rule(denial, "tool", encrypted_dir)
            if rule is None:
                raise ClaudeError("not_allowed", f"{item['tool']} cannot be allowed from here.")
            busy = chat.turn is not None
            # Before sending, so the new turn starts with it (and a running one matches it at once).
            had_rule = rule in chat.allowed
            chat.allowed.add(rule)
        # Same opening as :meth:`allow`, so the page shows it as "Allowed. Claude retried."
        prompt = ("I have now allowed this (its permission pop-up timed out before I saw it), "
                  f"so please go ahead and do it:\n- {item['tool']}: {item['summary']}")
        try:
            if busy:
                out = self.queue(chat.id, prompt)
            else:
                out = self.send(chat.id, prompt, cwd=cwd, encrypted_dir=encrypted_dir, notes_root=notes_root,
                                phi_notes=phi_notes)
        except Exception:
            # The retry never left: take the rule back and keep the question in the list.
            if not had_rule:
                with self._lock:
                    chat.allowed.discard(rule)
            raise
        with self._lock:
            self.missed.pop(ask_id, None)
            return {**out, "missed": len(self.missed), "queued": busy}

    def answer_permission(self, chat_id: Any, ask_id: Any, choice: Any, note: Any = None) -> dict[str, Any]:
        """The user's answer in the pop-up: ``once``, ``always``, ``wide``, ``chat`` or ``deny``.

        ``wide`` saves a folder or command-prefix rule (:func:`wide_rule`).

        Returns ``always_changed`` when a rule was saved, so the Api writes settings.json.
        """
        if choice not in ("once", "always", "wide", "chat", "deny"):
            raise ClaudeError("invalid_input", "Pick an answer.")
        if note is not None and (not isinstance(note, str) or len(note) > 2000):
            raise ClaudeError("invalid_input", "That note is too long.")
        chat = self._chat(chat_id)
        with self._lock:
            request = chat.asks.get(ask_id) if isinstance(ask_id, str) else None
            if request is None:
                raise ClaudeError("not_found", "That question is not waiting any more.")
            rule = None
            if choice == "always":
                rule = always_rule(request, self.encrypted_dir)
                if rule is None:
                    raise ClaudeError("not_allowed", "That cannot be allowed for good. Allow it once instead.")
                if rule not in self.always and len(self.always) >= MAX_ALWAYS_RULES:
                    raise ClaudeError("too_many", "Too many saved rules. Remove some first.")
            elif choice == "wide":
                wide = wide_rule(request, self.encrypted_dir)
                if wide is None:
                    raise ClaudeError("not_allowed", "That cannot be allowed for a whole folder or command. "
                                                     "Allow it once instead.")
                rule = wide[0]
                if rule not in self.always and len(self.always) >= MAX_ALWAYS_RULES:
                    raise ClaudeError("too_many", "Too many saved rules. Remove some first.")
            elif choice == "chat":
                rule = request_rule(request, "tool", self.encrypted_dir)
                if rule is None:
                    raise ClaudeError("not_allowed", f"{request.get('tool_name')} cannot be allowed from here.")
            allowed = choice != "deny"
            message = ""
            if not allowed:
                message = "The user said no in the VaultNotes pop-up."
                if note and note.strip():
                    message += f" Their note: {' '.join(note.split())}"
            # Only once Claude Code has the answer does anything change here.
            chat.asks.pop(ask_id, None)
            if not claude_permit.answer(self._permit_folder(chat), ask_id, allowed, message):
                raise ClaudeError("not_found", "That question is not waiting any more.")
            always_changed = choice in ("always", "wide") and rule not in self.always
            if choice in ("always", "wide"):
                self.always.add(rule)
            elif choice == "chat":
                chat.allowed.add(rule)
            elif not allowed and request.get("tool_use_id"):
                chat.refused.add(request["tool_use_id"])
            # Other questions on screen that the new rule now covers.
            covered = []
            if allowed and choice != "once":
                for other_id, other in list(chat.asks.items()):
                    if self._auto_answer(chat, other) == (True, ""):
                        claude_permit.answer(self._permit_folder(chat), other_id, True, "")
                        chat.asks.pop(other_id, None)
                        covered.append(other_id)
        self._emit("claude_event", {"chat": chat.id, "kind": "permission_done", "ids": [ask_id, *covered],
                                    "choice": choice})
        return {"always_changed": always_changed}

    # -- "Always allow" rules ------------------------------------------
    def load_always(self, stored: Any) -> None:
        """The saved rules, skipping anything that does not look like one."""
        rules = set()
        for item in stored if isinstance(stored, list) else []:
            if isinstance(item, str) and len(item) <= MAX_RULE_LENGTH and RULE_RE.match(item):
                rules.add(item)
            if len(rules) >= MAX_ALWAYS_RULES:
                break
        with self._lock:
            self.always = rules

    def always_list(self) -> list[str]:
        with self._lock:
            return sorted(self.always, key=str.casefold)

    def forget_always(self, rule: Any) -> bool:
        """Remove one saved rule (it applies from the next message on); False when it was not there."""
        with self._lock:
            if not isinstance(rule, str) or rule not in self.always:
                return False
            self.always.discard(rule)
            return True

    # -- queued messages ----------------------------------------------
    def _queue_folder(self, chat: _Chat) -> Path:
        return self.queue_root / chat.id

    def _settings_file(self, chat: _Chat) -> Path:
        return self.settings_root / f"{chat.id}.json"

    def queue(self, chat_id: Any, text: Any) -> dict[str, Any]:
        """Queue a message for the reply running in a chat; returns its ``id``."""
        if not isinstance(text, str) or not text.strip():
            raise ClaudeError("invalid_input", "Write a message first.")
        if len(text) > MAX_PROMPT_LENGTH:
            raise ClaudeError("invalid_input", "That message is too long.")
        chat = self._chat(chat_id)
        with self._lock:
            # Under the lock: a reply that ends now takes the leftovers after this.
            if chat.turn is None:
                raise ClaudeError("not_running", "Claude is not replying any more. Send it as a message.")
            try:
                queue_id = claude_queue.enqueue(self._queue_folder(chat), text)
            except OverflowError as exc:
                raise ClaudeError("too_many", f"Up to {claude_queue.MAX_QUEUED} messages can wait at once.") from exc
            except OSError as exc:
                raise ClaudeError("queue_failed", f"The message could not be queued ({type(exc).__name__}).") from exc
            chat.queued[queue_id] = text
        return {"id": queue_id}

    def unqueue(self, chat_id: Any, queue_id: Any) -> dict[str, Any]:
        """Take back a queued message; its text comes back. ``delivered`` when Claude has it."""
        chat = self._chat(chat_id)
        with self._lock:
            known = isinstance(queue_id, str) and chat.queued.pop(queue_id, None) is not None
        text = claude_queue.take(self._queue_folder(chat), queue_id) if known else None
        if text is None:
            raise ClaudeError("delivered", "Claude already has that message.")
        return {"text": text}

    def _report_delivered(self, chat: _Chat) -> None:
        """Tell the page which queued messages the hook handed to Claude."""
        with self._lock:
            if not chat.queued:
                return
            left = claude_queue.waiting(self._queue_folder(chat))
            gone = [q for q in chat.queued if q not in left]
            for queue_id in gone:
                del chat.queued[queue_id]
        if gone:
            self._emit("claude_event", {"chat": chat.id, "kind": "queue_delivered", "ids": gone})

    def _after_turn(self, chat: _Chat, done: dict[str, Any]) -> None:
        """The reply ended: what is still queued goes out next, or back to the page."""
        with self._lock:
            if not chat.queued:
                return
            leftovers = claude_queue.take_all(self._queue_folder(chat))
            delivered = [q for q in chat.queued if q not in {i for i, _ in leftovers}]
            chat.queued = {}
        if delivered:
            self._emit("claude_event", {"chat": chat.id, "kind": "queue_delivered", "ids": delivered})
        if not leftovers:
            return
        ids = [i for i, _ in leftovers]
        text = "\n\n".join(t.strip() for _, t in leftovers)
        # Not after a stop, an error or a refusal: the user decides what comes next.
        stopped = done.get("stopped") or done.get("interrupted")
        if stopped or not done.get("ok") or done.get("denials") or done.get("gone") or not chat.opts:
            self._emit("claude_event", {"chat": chat.id, "kind": "queue_returned", "ids": ids, "text": text})
            return
        self._emit("claude_event", {"chat": chat.id, "kind": "queue_sent", "ids": ids, "text": text})
        try:
            self.send(chat.id, text, **chat.opts)
        except ClaudeError as exc:
            self._emit("claude_event", {"chat": chat.id, "kind": "queue_returned", "ids": ids, "text": text,
                                        "message": exc.message})

    def stop(self, chat_id: Any) -> None:
        """Stop the reply being written in a chat (Claude Code stops its agents too); the process stays."""
        chat = self._chat(chat_id)
        turn = chat.turn
        if turn is not None:
            turn.interrupt(self.stop_grace)

    def end(self, chat_id: Any) -> None:
        """End a chat's process: the reply and every agent running in it stop."""
        chat = self._chat(chat_id)
        live = chat.live or chat.turn
        if live is not None:
            live.kill()

    def allow(
        self, chat_id: Any, ids: Any, scope: Any, *, cwd: Path, encrypted_dir: Path, notes_root: Path,
        phi_notes: bool = False,
    ) -> dict[str, Any]:
        """Allow the denied actions the user picked in this chat, and let Claude retry."""
        if scope not in ("exact", "tool") or not isinstance(ids, list) or not ids:
            raise ClaudeError("invalid_input", "Pick what to allow.")
        chat = self._chat(chat_id)
        rules, summaries = [], []
        for tool_use_id in ids[:20]:
            denial = chat.denials.get(tool_use_id) if isinstance(tool_use_id, str) else None
            if denial is None:
                raise ClaudeError("not_found", "That request is not waiting any more.")
            rule = allow_rule(denial, scope, encrypted_dir)
            if rule is None:
                if scope == "exact":
                    raise ClaudeError("not_allowed", "That cannot be allowed one use at a time.")
                raise ClaudeError("not_allowed", f"{denial.get('tool_name')} cannot be allowed from here.")
            rules.append(rule)
            summaries.append(f"{denial['tool_name']}: {summarize_tool(denial['tool_name'], denial.get('tool_input'))}")
        chat.allowed.update(rules)
        prompt = "I have now allowed this, so please go ahead and retry it:\n" + "\n".join(f"- {s}" for s in summaries[:5])
        return self.send(chat.id, prompt, cwd=cwd, encrypted_dir=encrypted_dir, notes_root=notes_root,
                         phi_notes=phi_notes)

    def forget(self, chat_id: Any) -> None:
        """Take a chat off the list (Claude Code's own history file is left alone)."""
        chat = self._chat(chat_id)
        live = chat.live or chat.turn
        if live is not None:
            live.kill()
        with self._lock:
            self._chats.pop(chat.id, None)
            chat.queued = {}
        claude_queue.clear(self._queue_folder(chat))
        try:
            self._settings_file(chat).unlink(missing_ok=True)
        except OSError:
            pass
        self._changed()

    def seen(self, chat_id: Any) -> bool:
        """The user opened the chat after its reply ended; True when that changed anything."""
        chat = self._chat(chat_id)
        with self._lock:
            if chat.turn is not None or not chat.unseen:
                return False
            chat.unseen = False
        self._changed()
        return True

    def history(self, chat_id: Any, cwd: Path) -> list[dict[str, Any]]:
        chat = self._chat(chat_id)
        return read_history(chat.session_id, cwd) if chat.session_id else []

    def stop_all(self) -> None:
        """The app is closing: end every chat process (agents included)."""
        with self._lock:
            lives = {id(p): p for c in self._chats.values() for p in (c.live, c.turn) if p is not None}
        for live in lives.values():
            live.kill()
