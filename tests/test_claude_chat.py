"""The Claude space: chats with Claude Code that is off until the user allows it.

A fake ``claude`` process stands in for the real program, so these tests never
start Claude Code or touch the network.
"""

from __future__ import annotations

import json
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from vaultnotes import claude_chat, claude_permit, claude_queue, juno_policy
from vaultnotes.api import Api
from vaultnotes.backup.gdrive_auth import TokenStore
from vaultnotes.claude_chat import (
    MAX_CHATS_KEPT,
    MAX_PROMPT_LENGTH,
    MAX_RUNNING,
    ClaudeError,
    ClaudeManager,
    Translator,
    allow_rule,
    always_rule,
    build_args,
    build_terminal_args,
    clean_title,
    command_prefix,
    deny_rules,
    folder_ok,
    history_path,
    is_hook_block,
    is_post_tool,
    names_folder,
    read_history,
    summarize_tool,
    terminal_command,
    user_line,
    wide_covers,
    wide_rule,
)
from vaultnotes.config import Config
from vaultnotes.storage.ai_store import UnavailableAIStore

SESSION = "46733bfa-5ee0-455a-b5eb-e27c48027277"
SESSION_2 = "11111111-2222-3333-4444-555555555555"


# ----------------------------------------------------------------------
# A fake claude process and a way to wait for its reply
# ----------------------------------------------------------------------
def line(obj: dict[str, Any]) -> bytes:
    return json.dumps(obj).encode() + b"\n"


def delta(text: str, message_id: str = "msg_1") -> bytes:
    return line({"type": "stream_event", "session_id": SESSION,
                 "event": {"type": "content_block_delta", "index": 0,
                           "delta": {"type": "text_delta", "text": text}}})


def message_start(message_id: str = "msg_1") -> bytes:
    return line({"type": "stream_event", "session_id": SESSION,
                 "event": {"type": "message_start", "message": {"id": message_id}}})


def assistant(blocks: list[dict[str, Any]], message_id: str = "msg_1") -> bytes:
    return line({"type": "assistant", "session_id": SESSION,
                 "message": {"id": message_id, "role": "assistant", "content": blocks}})


def result(**extra: Any) -> bytes:
    return line({"type": "result", "subtype": "success", "is_error": False, "session_id": SESSION,
                 "total_cost_usd": 0.01, "duration_ms": 50, "permission_denials": [], **extra})


class FakeStdin:
    def __init__(self) -> None:
        self.data = b""
        self.closed = False

    def write(self, data: bytes) -> None:
        self.data += data

    def flush(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True


class FakeProcess:
    """Prints ``lines`` and ends; with ``hold`` it waits until it is killed.

    It counts as exited (``poll``) once its last line is out, so a message sent
    after its reply goes to a new process, as with a real one that exited.
    """

    def __init__(self, lines: list[bytes], *, code: int = 0, stderr: bytes = b"", hold: bool = False) -> None:
        self.stdin = FakeStdin()
        self.pid = 4242
        self._lines = lines
        self._code = code
        self.stderr = iter([stderr] if stderr else [])
        self._killed = threading.Event()
        self._hold = hold
        self.killed = False
        self.exited = False
        self.stdout = self._out()

    def _last(self, lines: list[bytes]):
        """Yield ``lines``, counting as exited once the last one is out."""
        for index, item in enumerate(lines):
            if index == len(lines) - 1:
                self.exited = True
            yield item
        self.exited = True

    def _out(self):
        if not self._hold:
            yield from self._last(self._lines)
            return
        yield from self._lines
        self._killed.wait(5)
        self.exited = True

    def poll(self) -> int | None:
        return self._code if self.exited else None

    def wait(self) -> int:
        return self._code

    def kill(self) -> None:
        self.killed = True
        self._killed.set()


def settings_of(argv: list[str]) -> dict[str, Any]:
    """What ``--settings`` holds: a file path or inline JSON; ``{}`` without it."""
    if "--settings" not in argv:
        return {}
    value = argv[argv.index("--settings") + 1]
    return json.loads(value if value.lstrip().startswith("{") else Path(value).read_text(encoding="utf-8"))


class Harness:
    """A manager with a fake spawn; ``replies`` is what each next process prints."""

    def __init__(self, tmp_path: Path, replies: list[Any], **manager_kw: Any) -> None:
        self.events: list[dict[str, Any]] = []
        self.spawned: list[tuple[list[str], str, FakeProcess]] = []
        #: ``--settings`` of each spawn, read when it started (the file is rewritten each turn).
        self.settings: list[dict[str, Any]] = []
        self.changes = 0
        self._replies = list(replies)
        self._done = threading.Event()
        self.root = tmp_path / "notes"
        self.root.mkdir(exist_ok=True)
        self.encrypted = self.root / "vaults" / "encrypted"
        self.queue_root = tmp_path / "queue"
        self.permit_root = tmp_path / "permit"
        self.manager = ClaudeManager(
            self._emit, self._changed, spawn=self._spawn, find=lambda: "claude", kill=lambda p: p.kill(),
            queue_root=self.queue_root, permit_root=self.permit_root, **{"stop_grace": 0.3, **manager_kw},
        )

    def _emit(self, name: str, data: dict[str, Any]) -> None:
        assert name == "claude_event"
        self.events.append(data)
        if data["kind"] == "done":
            self._done.set()

    def _changed(self) -> None:
        self.changes += 1

    def _spawn(self, argv: list[str], cwd: str, env: dict[str, str]) -> FakeProcess:
        proc = self._replies.pop(0)
        self.spawned.append((argv, cwd, proc))
        self.settings.append(settings_of(argv))
        return proc

    def send(self, chat_id: Any, text: Any, wait: bool = True, context: str = "") -> dict[str, Any]:
        self._done.clear()
        self.events.clear()
        res = self.manager.send(chat_id, text, cwd=self.root, encrypted_dir=self.encrypted, notes_root=self.root,
                                context=context)
        if wait:
            self.wait()
        return res

    def wait(self) -> None:
        assert self._done.wait(5), "the reply never finished"
        # the sender thread emits "done" then saves; give it a moment to settle
        for _ in range(100):
            if all(not c["running"] for c in self.manager.chats()):
                break
            threading.Event().wait(0.01)

    def kinds(self) -> list[str]:
        return [e["kind"] for e in self.events]


def reply(*lines: bytes, **kw: Any) -> FakeProcess:
    return FakeProcess(list(lines), **kw)


def eventually(check: Any, seconds: float = 3.0) -> bool:
    """Whether ``check()`` turns true soon: saving happens just after the page hears "done"."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.01)
    return bool(check())


# ----------------------------------------------------------------------
# What the page is shown
# ----------------------------------------------------------------------
def test_streamed_text_is_not_repeated_by_the_final_message() -> None:
    tr = Translator()
    out = tr.feed(json.loads(message_start()))
    out += tr.feed(json.loads(delta("Hi ")))
    out += tr.feed(json.loads(delta("there")))
    out += tr.feed(json.loads(assistant([{"type": "text", "text": "Hi there"}])))
    assert [e["text"] for e in out] == ["Hi ", "there"]
    assert tr.session_id == SESSION


def test_text_without_partial_output_comes_from_the_final_message() -> None:
    tr = Translator()
    out = tr.feed(json.loads(assistant([{"type": "text", "text": "All at once"}], "msg_9")))
    assert out == [{"kind": "text", "text": "All at once"}]


def test_tool_calls_and_their_results() -> None:
    tr = Translator()
    out = tr.feed(json.loads(assistant([
        {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "C:/n/a.md"}},
    ])))
    assert out == [{"kind": "tool", "id": "t1", "name": "Read", "summary": "C:/n/a.md"}]
    # The same block repeated is shown once.
    assert tr.feed(json.loads(assistant([{"type": "tool_use", "id": "t1", "name": "Read", "input": {}}]))) == []
    res = tr.feed({"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": "t1", "content": "x" * 5000, "is_error": True},
    ]}})
    assert res[0]["ok"] is False and res[0]["id"] == "t1"
    assert len(res[0]["preview"]) < 900


def test_a_sub_agents_own_messages_are_not_drawn() -> None:
    tr = Translator()
    obj = json.loads(assistant([{"type": "text", "text": "inner"}]))
    obj["parent_tool_use_id"] = "toolu_x"
    assert tr.feed(obj) == []


def task(subtype: str, **extra: Any) -> dict[str, Any]:
    """A ``system`` task line shaped like Claude Code 2.1's."""
    return {"type": "system", "subtype": subtype, "task_id": "a5749c51e2f0e47af", "session_id": SESSION,
            "tool_use_id": "toolu_vrtx_01", **extra}


def test_an_agent_is_followed_from_start_to_finish() -> None:
    tr = Translator()
    (started,) = tr.feed(task("task_started", description="Spike iText\nfork", subagent_type="general-purpose",
                              is_backgrounded=True, task_type="local_agent", prompt="secret long prompt"))
    assert started == {"kind": "agent", "id": "a5749c51e2f0e47af", "state": "running", "title": "Spike iText fork",
                       "type": "general-purpose", "background": True}
    (progress,) = tr.feed(task("task_progress", description="Reading a.txt", last_tool_name="Read",
                               usage={"total_tokens": 9, "tool_uses": 3, "duration_ms": 1200}))
    assert progress == {"kind": "agent", "id": "a5749c51e2f0e47af", "state": "running", "now": "Reading a.txt",
                        "tools": 3, "ms": 1200}
    (updated,) = tr.feed(task("task_updated", patch={"status": "completed", "end_time": 1}))
    assert updated["state"] == "done"
    (note,) = tr.feed(task("task_notification", status="completed", summary="x" * 900, output_file="C:/t/a.output",
                           usage={"tool_uses": 4, "duration_ms": 2000}))
    assert note["state"] == "done" and note["tools"] == 4 and len(note["now"]) <= 200
    assert "output_file" not in note and "prompt" not in started  # paths and prompts stay out of the page


def test_agent_states_and_background_commands() -> None:
    tr = Translator()
    for status, state in (("failed", "failed"), ("killed", "stopped"), ("running", "running"), ("error", "failed")):
        assert tr.feed(task("task_notification", status=status))[0]["state"] == state
    (cmd,) = tr.feed(task("task_started", description="dotnet test", task_type="local_bash"))
    assert cmd["type"] == "command" and cmd["background"] is False


def test_bad_task_lines_are_ignored() -> None:
    tr = Translator()
    for junk in (task("task_started", task_id="../x"), task("task_started", task_id=5), task("hook_started"),
                 task("task_notification", status=None), task("task_updated", patch="done"),
                 {"type": "system", "subtype": "init"}):
        assert tr.feed(junk) == []


def test_a_burst_of_agent_progress_reaches_the_page_as_its_latest_state(tmp_path: Path) -> None:
    h = Harness(tmp_path, [reply(
        line(task("task_started", description="List files", subagent_type="Explore")),
        *[line(task("task_progress", description=f"Step {i}", usage={"tool_uses": i, "duration_ms": i}))
          for i in range(1, 30)],
        line(task("task_notification", status="completed", summary="Found 3")),
        result(),
    )])
    h.send(None, "go")
    agents = [e for e in h.events if e["kind"] == "agent"]
    assert 1 <= len(agents) <= 31
    assert any(e.get("title") == "List files" for e in agents)
    assert agents[-1]["state"] == "done" and agents[-1]["now"] == "Found 3"
    assert h.kinds()[-1] == "done"


def test_junk_lines_are_ignored() -> None:
    tr = Translator()
    for junk in (None, 5, "x", [], {}, {"type": "stream_event", "event": 3}, {"type": "assistant", "message": 4},
                 {"type": "user", "message": {"content": "text"}}):
        assert tr.feed(junk) == []


def test_done_carries_denials_and_errors() -> None:
    tr = Translator()
    (done,) = tr.feed(json.loads(result(permission_denials=[
        {"tool_name": "Write", "tool_use_id": "t9", "tool_input": {"file_path": "C:/n/x.md"}},
        {"tool_name": "Bad"},
    ])))
    assert done["ok"] is True and [d["tool_use_id"] for d in done["denials"]] == ["t9"]
    tr = Translator()
    (failed,) = tr.feed({"type": "result", "subtype": "error_max_turns", "is_error": True, "result": "Too long"})
    assert failed["ok"] is False and failed["error"] == "Too long"


def test_summaries_are_one_short_line() -> None:
    assert summarize_tool("PowerShell", {"command": "git\n  status"}) == "git status"
    assert summarize_tool("Grep", {"pattern": "todo", "path": "plain"}) == "todo in plain"
    assert summarize_tool("Mystery", {"description": "does a thing"}) == "does a thing"
    assert len(summarize_tool("Read", {"file_path": "x" * 1000})) <= 300
    assert summarize_tool("Read", "not a dict") == ""


# ----------------------------------------------------------------------
# The command line is built in Python only
# ----------------------------------------------------------------------
def test_build_args() -> None:
    argv = build_args("claude", session_id=SESSION, allowed={"Edit(C:/a b.md)", "Read"},
                      denied=["Read(C:/v/**)"], prompt="be careful")
    assert argv[:2] == ["claude", "-p"]
    assert argv[argv.index("--resume") + 1] == SESSION
    assert argv[argv.index("--permission-mode") + 1] == "default"
    allowed_at = argv.index("--allowedTools")
    assert argv[allowed_at + 1:allowed_at + 3] == ["Edit(C:/a b.md)", "Read"]
    assert argv[argv.index("--disallowedTools") + 1] == "Read(C:/v/**)"
    bare = build_args("claude", session_id=None, allowed=[], denied=[], prompt="p")
    assert "--resume" not in bare and "--allowedTools" not in bare and "--disallowedTools" not in bare


def test_the_encrypted_vault_is_denied_to_reads_and_edits(tmp_path: Path) -> None:
    rules = deny_rules(tmp_path / "vaults" / "encrypted")
    posix = (tmp_path / "vaults" / "encrypted").as_posix()
    assert rules == [f"Read({posix}/**)", f"Edit({posix}/**)"]


# ----------------------------------------------------------------------
# Allow rules come from a reported denial, never from the page
# ----------------------------------------------------------------------
ENC = Path("C:/notes/vaults/encrypted")


def test_allow_rule_for_a_file_write() -> None:
    denial = {"tool_name": "Write", "tool_input": {"file_path": r"C:\notes\ai-notes\x.md"}}
    assert allow_rule(denial, "exact", ENC) == "Edit(C:/notes/ai-notes/x.md)"
    assert allow_rule(denial, "tool", ENC) == "Write"


def test_allow_rule_never_covers_the_encrypted_vault() -> None:
    denial = {"tool_name": "Edit", "tool_input": {"file_path": "C:/notes/vaults/Encrypted/n.vnote"}}
    assert allow_rule(denial, "exact", ENC) is None


def test_allow_rule_for_a_command() -> None:
    denial = {"tool_name": "PowerShell", "tool_input": {"command": "python notes.py list ai"}}
    assert allow_rule(denial, "exact", ENC) == "PowerShell(python notes.py list ai)"
    assert allow_rule(denial, "tool", ENC) == "PowerShell"


@pytest.mark.parametrize("command", ["Write-Host (1+1)", "ls *", "a\nb", "git status:", ""])
def test_a_command_a_rule_cannot_spell_gets_no_exact_rule(command: str) -> None:
    denial = {"tool_name": "PowerShell", "tool_input": {"command": command}}
    assert allow_rule(denial, "exact", ENC) is None


def test_allow_rule_for_a_web_address_is_its_domain() -> None:
    denial = {"tool_name": "WebFetch", "tool_input": {"url": "https://docs.example.com/page?q=1"}}
    assert allow_rule(denial, "exact", ENC) == "WebFetch(domain:docs.example.com)"


@pytest.mark.parametrize("name", ["mcp__claude_ai_Atlassian_Rovo__getJiraIssue", "mcp__claude-in-chrome__navigate"])
def test_allow_rule_for_an_mcp_tool_is_the_tool(name: str) -> None:
    denial = {"tool_name": name, "tool_input": {"issueIdOrKey": "DATAINGEST-1"}}
    assert allow_rule(denial, "exact", ENC) == name
    assert allow_rule(denial, "tool", ENC) == name


@pytest.mark.parametrize("denial", [
    {}, {"tool_name": "Read(x)", "tool_input": {}}, {"tool_name": "Write", "tool_input": "x"},
    {"tool_name": "Write", "tool_input": {"file_path": "C:/a/(b).md"}}, {"tool_name": 5, "tool_input": {}},
])
def test_odd_denials_get_no_rule(denial: dict[str, Any]) -> None:
    assert allow_rule(denial, "exact", ENC) is None
    assert allow_rule({**denial}, "bogus", ENC) is None


# ----------------------------------------------------------------------
# Sending, replying, stopping
# ----------------------------------------------------------------------
def test_a_reply_streams_and_the_chat_is_saved(tmp_path: Path) -> None:
    h = Harness(tmp_path, [reply(
        message_start(), delta("Hel"), delta("lo"),
        assistant([{"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "a.md"}}]),
        line({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": "hi"}]}}),
        result(),
    )])
    sent = h.send(None, "  Summarize my notes\nplease  ")
    chat_id = sent["chat"]["id"]
    assert h.kinds() == ["text", "tool", "tool_result", "done"]
    assert h.events[0] == {"chat": chat_id, "kind": "text", "text": "Hello"}  # one flush, merged
    assert h.events[-1]["gone"] is False and h.events[-1]["ok"] is True
    # The message went in on stdin as one JSON line, never on the command line,
    # and stdin stays open for the next one.
    argv, cwd, proc = h.spawned[0]
    assert json.loads(proc.stdin.data) == {
        "type": "user", "message": {"role": "user", "content": "  Summarize my notes\nplease  "}}
    assert proc.stdin.data.endswith(b"\n") and not proc.stdin.closed
    assert "Summarize" not in " ".join(argv)
    assert cwd == str(h.root)
    assert h.manager.dump() == [{"id": chat_id, "session": SESSION, "title": "Summarize my notes",
                                 "updated": h.manager.dump()[0]["updated"],
                                 "outcome": "replied", "unseen": True}]
    assert eventually(lambda: h.changes >= 1)


def test_the_next_message_resumes_the_session(tmp_path: Path) -> None:
    h = Harness(tmp_path, [reply(delta("a"), result()), reply(delta("b"), result())])
    chat_id = h.send(None, "one")["chat"]["id"]
    assert "--resume" not in h.spawned[0][0]
    h.send(chat_id, "two")
    argv = h.spawned[1][0]
    assert argv[argv.index("--resume") + 1] == SESSION
    assert [c["id"] for c in h.manager.chats()] == [chat_id]


def test_only_one_reply_at_a_time_per_chat(tmp_path: Path) -> None:
    h = Harness(tmp_path, [reply(delta("a"), hold=True)])
    chat_id = h.send(None, "one", wait=False)["chat"]["id"]
    with pytest.raises(ClaudeError) as exc:
        h.manager.send(chat_id, "two", cwd=h.root, encrypted_dir=h.encrypted, notes_root=h.root)
    assert exc.value.code == "busy"
    h.manager.stop(chat_id)
    h.wait()


def test_stop_ends_the_process_and_the_page_hears_it(tmp_path: Path) -> None:
    h = Harness(tmp_path, [reply(delta("a"), hold=True)])
    chat_id = h.send(None, "one", wait=False)["chat"]["id"]
    h.manager.stop(chat_id)
    h.wait()
    assert h.spawned[0][2].killed
    done = h.events[-1]
    assert done["kind"] == "done" and done.get("stopped") is True and done["ok"] is True


def test_a_process_that_dies_reports_its_error(tmp_path: Path) -> None:
    h = Harness(tmp_path, [reply(code=1, stderr=b"Error: not logged in\n")])
    h.send(None, "hi")
    done = h.events[-1]
    assert done["ok"] is False and "not logged in" in done["error"]
    assert done["gone"] is True and h.manager.chats() == []  # it never got a session: no chat kept


def test_a_failed_start_keeps_nothing(tmp_path: Path) -> None:
    h = Harness(tmp_path, [])
    h.manager._spawn = lambda *a: (_ for _ in ()).throw(OSError("nope"))
    with pytest.raises(ClaudeError) as exc:
        h.send(None, "hi", wait=False)
    assert exc.value.code == "start_failed" and h.manager.chats() == []


@pytest.mark.parametrize(
    "text",
    [None, 5, "", "   \n", pytest.param("x" * (MAX_PROMPT_LENGTH + 1), id="too-long")],
)
def test_bad_messages_are_refused(tmp_path: Path, text: Any) -> None:
    h = Harness(tmp_path, [])
    with pytest.raises(ClaudeError) as exc:
        h.send(None, text, wait=False)
    assert exc.value.code == "invalid_input" and h.spawned == []


def test_unknown_chats_and_missing_claude(tmp_path: Path) -> None:
    h = Harness(tmp_path, [])
    for bad in ("nope", 7, ["x"]):
        with pytest.raises(ClaudeError) as exc:
            h.manager.send(bad, "hi", cwd=h.root, encrypted_dir=h.encrypted, notes_root=h.root)
        assert exc.value.code == "not_found"
    h.manager._find = lambda: None
    with pytest.raises(ClaudeError) as exc:
        h.send(None, "hi", wait=False)
    assert exc.value.code == "no_claude" and h.manager.available() is False


@pytest.mark.parametrize("text", ["/mcp", "  /login  ", "/permissions", "/model opus"])
def test_terminal_commands_are_recognised(text: str) -> None:
    assert terminal_command(text) == text.strip()


@pytest.mark.parametrize(
    "text",
    [None, 5, "", "/review-pr 123", "/code-review", "mcp", "please run /mcp", "/MCP", "/mcp\n/login",
     "/mcp \x07", "/" + "m" * 50, "/model " + "x" * 400],
)
def test_other_text_is_not_a_terminal_command(text: Any) -> None:
    assert terminal_command(text) is None


def test_build_terminal_args_keeps_the_vault_denied_and_ends_options() -> None:
    argv = build_terminal_args("claude", command="/mcp", denied=["Read(x/**)"], prompt="P")
    assert argv[0] == "claude" and "-p" not in argv and "--resume" not in argv
    assert argv[argv.index("--disallowedTools") + 1] == "Read(x/**)"
    assert argv[-2:] == ["--", "/mcp"]  # the variadic deny list cannot swallow the command


def test_a_terminal_command_opens_a_window_not_a_reply(tmp_path: Path) -> None:
    h = Harness(tmp_path, [])
    opened: list[tuple[list[str], str]] = []
    h.manager._console = lambda argv, cwd, env: opened.append((argv, cwd))
    res = h.send(None, "/mcp", wait=False)
    assert res == {"terminal": "/mcp"}
    assert h.spawned == [] and h.manager.chats() == [] and h.changes == 0
    argv, cwd = opened[0]
    assert cwd == str(h.root) and argv[-1] == "/mcp"
    assert any(str(h.encrypted.as_posix()) in a for a in argv)  # still denied in the window


def test_a_terminal_that_cannot_open_says_so(tmp_path: Path) -> None:
    h = Harness(tmp_path, [])

    def boom(argv: list[str], cwd: str, env: dict[str, str]) -> None:
        raise OSError("no console")

    h.manager._console = boom
    with pytest.raises(ClaudeError) as exc:
        h.send(None, "/login", wait=False)
    assert exc.value.code == "start_failed" and "/login" in exc.value.message


def test_skills_still_go_to_claude(tmp_path: Path) -> None:
    h = Harness(tmp_path, [reply(result())])
    h.manager._console = lambda *a: pytest.fail("a skill must not open a terminal")
    h.send(None, "/review-pr 123")
    assert h.spawned[0][2].stdin.data == user_line("/review-pr 123")


def test_only_a_few_replies_run_at_once(tmp_path: Path) -> None:
    h = Harness(tmp_path, [reply(hold=True) for _ in range(MAX_RUNNING + 1)])
    ids = [h.send(None, f"chat {i}", wait=False)["chat"]["id"] for i in range(MAX_RUNNING)]
    with pytest.raises(ClaudeError) as exc:
        h.send(None, "one more", wait=False)
    assert exc.value.code == "too_many"
    h.manager.stop_all()
    assert all(h.spawned[i][2].killed for i in range(MAX_RUNNING)) and len(ids) == MAX_RUNNING


# ----------------------------------------------------------------------
# Allow: a denial becomes a rule for that chat and Claude retries
# ----------------------------------------------------------------------
def denial_reply() -> FakeProcess:
    return reply(result(permission_denials=[
        {"tool_name": "Write", "tool_use_id": "t7", "tool_input": {"file_path": "C:/notes/ai-notes/x.md", "content": "c"}},
        {"tool_name": "PowerShell", "tool_use_id": "t8", "tool_input": {"command": "Write-Host (1)"}},
    ]))


def test_denials_become_cards(tmp_path: Path) -> None:
    h = Harness(tmp_path, [denial_reply()])
    h.send(None, "write it")
    cards = h.events[-1]["denials"]
    assert cards == [
        {"id": "t7", "tool": "Write", "summary": "C:/notes/ai-notes/x.md", "exact": True},
        {"id": "t8", "tool": "PowerShell", "summary": "Write-Host (1)", "exact": False},
    ]


def test_allow_adds_a_rule_and_resumes(tmp_path: Path) -> None:
    h = Harness(tmp_path, [denial_reply(), reply(delta("done"), result())])
    chat_id = h.send(None, "write it")["chat"]["id"]
    h._done.clear()
    h.events.clear()
    h.manager.allow(chat_id, ["t7"], "exact", cwd=h.root, encrypted_dir=h.encrypted, notes_root=h.root)
    h.wait()
    argv, _, proc = h.spawned[1]
    assert h.settings[1]["permissions"]["allow"] == ["Edit(C:/notes/ai-notes/x.md)"]
    assert "--allowedTools" not in argv
    assert argv[argv.index("--resume") + 1] == SESSION
    assert b"retry" in proc.stdin.data and b"C:/notes/ai-notes/x.md" in proc.stdin.data


def test_allow_a_whole_tool_for_the_chat(tmp_path: Path) -> None:
    h = Harness(tmp_path, [denial_reply(), reply(result()), reply(result())])
    chat_id = h.send(None, "go")["chat"]["id"]
    h._done.clear()
    h.manager.allow(chat_id, ["t8"], "tool", cwd=h.root, encrypted_dir=h.encrypted, notes_root=h.root)
    h.wait()
    h.send(chat_id, "again")
    assert "PowerShell" in h.settings[2]["permissions"]["allow"]  # still allowed on the next message


@pytest.mark.parametrize("ids,scope,code", [
    (["nope"], "exact", "not_found"),
    (["t8"], "exact", "not_allowed"),   # a command with brackets cannot be allowed one use at a time
    (["t7"], "everything", "invalid_input"),
    ([], "exact", "invalid_input"),
    ("t7", "exact", "invalid_input"),
])
def test_allow_refuses_what_it_cannot_do(tmp_path: Path, ids: Any, scope: Any, code: str) -> None:
    h = Harness(tmp_path, [denial_reply()])
    chat_id = h.send(None, "go")["chat"]["id"]
    with pytest.raises(ClaudeError) as exc:
        h.manager.allow(chat_id, ids, scope, cwd=h.root, encrypted_dir=h.encrypted, notes_root=h.root)
    assert exc.value.code == code
    assert len(h.spawned) == 1


def test_a_new_message_forgets_old_denials(tmp_path: Path) -> None:
    h = Harness(tmp_path, [denial_reply(), reply(result())])
    chat_id = h.send(None, "go")["chat"]["id"]
    h.send(chat_id, "never mind")
    with pytest.raises(ClaudeError):
        h.manager.allow(chat_id, ["t7"], "exact", cwd=h.root, encrypted_dir=h.encrypted, notes_root=h.root)


# ----------------------------------------------------------------------
# The status the chat list shows
# ----------------------------------------------------------------------
SLACK_SEND = "mcp__plugin_slack_slack__slack_send_message"


def status_of(h: Harness, chat_id: str) -> str:
    return next(c["status"] for c in h.manager.chats() if c["id"] == chat_id)


def posting_reply(tool: str = SLACK_SEND, *, failed: bool = False) -> FakeProcess:
    return reply(
        assistant([{"type": "tool_use", "id": "tp", "name": tool, "input": {"text": "hi"}}]),
        line({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "tp", "content": "x", "is_error": failed}]}}),
        result(),
    )


@pytest.mark.parametrize(("name", "posts"), [
    (SLACK_SEND, True),
    ("mcp__slack__slack_schedule_message", True),
    ("mcp__atlassian__addOrEditJiraIssueComment", True),
    ("mcp__atlassian__createJiraIssue", True),
    ("mcp__plugin_slack_slack__slack_send_message_draft", False),  # a draft is not posted
    ("mcp__atlassian__getJiraIssue", False),
    ("slack_send_message", False),  # not an MCP tool
    ("Bash", False), (None, False), (5, False),
])
def test_which_tools_count_as_posting(name: Any, posts: bool) -> None:
    assert is_post_tool(name) is posts


def test_a_plain_reply_waits_until_the_chat_is_opened(tmp_path: Path) -> None:
    h = Harness(tmp_path, [reply(delta("hi"), result())])
    chat_id = h.send(None, "hello")["chat"]["id"]
    assert status_of(h, chat_id) == "reply"
    before = h.changes
    assert h.manager.seen(chat_id) is True
    assert status_of(h, chat_id) == "idle"
    assert h.changes == before + 1  # saved, so a restart keeps it seen
    assert h.manager.seen(chat_id) is False
    assert "unseen" not in h.manager.dump()[0]


def test_a_reply_that_posts_shows_posted(tmp_path: Path) -> None:
    h = Harness(tmp_path, [posting_reply(), reply(delta("ok"), result())])
    chat_id = h.send(None, "post it")["chat"]["id"]
    assert status_of(h, chat_id) == "posted"
    h.manager.seen(chat_id)
    assert status_of(h, chat_id) == "posted"  # still done after it is opened
    h.send(chat_id, "thanks")  # the next reply posts nothing
    assert status_of(h, chat_id) == "reply"


def test_a_post_that_failed_or_was_blocked_is_not_posted(tmp_path: Path) -> None:
    h = Harness(tmp_path, [posting_reply(failed=True)])
    chat_id = h.send(None, "post it")["chat"]["id"]
    assert status_of(h, chat_id) == "reply"


def test_failed_denied_and_stopped_replies(tmp_path: Path) -> None:
    h = Harness(tmp_path, [
        reply(result(subtype="error_max_turns", is_error=True, result="Too long")),
        denial_reply(),
        reply(delta("a"), hold=True),
    ])
    chat_id = h.send(None, "one")["chat"]["id"]
    assert status_of(h, chat_id) == "failed"
    h.manager.seen(chat_id)
    assert status_of(h, chat_id) == "failed"  # stays red until the next message
    h.send(chat_id, "write it")
    assert status_of(h, chat_id) == "ask"  # Allow cards wait for the user
    h.send(chat_id, "three", wait=False)
    assert status_of(h, chat_id) == "working"
    h.manager.stop(chat_id)
    h.wait()
    assert status_of(h, chat_id) == "idle"  # the user stopped it, so they know


def test_a_pop_up_shows_the_chat_waiting_for_the_user(tmp_path: Path) -> None:
    gate = threading.Event()
    h = Harness(tmp_path, [AskingProcess([message_start()], [result()], gate)])
    chat_id = h.send(None, "write it", wait=False)["chat"]["id"]
    assert status_of(h, chat_id) == "working"
    thread, _ = tool_asks(h.permit_root / chat_id, WRITE_REQ)
    ev = first(h, "permission")
    assert status_of(h, chat_id) == "ask"
    h.manager.answer_permission(chat_id, ev["id"], "once")
    thread.join(3)
    assert status_of(h, chat_id) == "working"
    gate.set()
    h.wait()
    assert status_of(h, chat_id) == "reply"


def test_posted_is_per_reply_in_a_process_kept_open() -> None:
    tr = Translator()
    tr.feed(json.loads(assistant([{"type": "tool_use", "id": "tp", "name": SLACK_SEND, "input": {}}])))
    tr.feed({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "tp", "content": "x"}]}})
    assert tr.posted is True
    tr.begin()  # the next reply in the same process
    assert tr.posted is False


def test_agents_still_running_show_working_and_their_pop_ups_ask() -> None:
    manager = ClaudeManager(lambda *_: None)
    manager.load([{"id": "a" * 32, "session": SESSION, "title": "t", "outcome": "replied", "unseen": True}])
    chat = manager._chat("a" * 32)
    assert chat.status() == "reply"
    assert chat.status(agents=2) == "working"
    chat.asks["x"] = WRITE_REQ  # an agent's question, after the reply ended
    assert chat.status(agents=2) == "ask"


def test_the_status_survives_a_restart() -> None:
    manager = ClaudeManager(lambda *_: None)
    base = {"session": SESSION, "title": "t", "updated": "2026-01-01T00:00:00+00:00"}
    manager.load([
        {**base, "id": "a" * 32, "outcome": "posted"},
        {**base, "id": "b" * 32, "outcome": "replied", "unseen": True},
        {**base, "id": "c" * 32, "outcome": "denied", "unseen": True},  # its cards are gone
        {**base, "id": "d" * 32, "outcome": "bogus", "unseen": "yes"},
        {**base, "id": "e" * 32, "outcome": "failed"},
    ])
    assert {c["id"][0]: c["status"] for c in manager.chats()} == {
        "a": "posted", "b": "reply", "c": "reply", "d": "idle", "e": "failed"}
    dumped = {c["id"][0]: c for c in manager.dump()}
    assert dumped["a"]["outcome"] == "posted" and "unseen" not in dumped["a"]
    assert dumped["b"]["unseen"] is True and "outcome" not in dumped["d"]


# ----------------------------------------------------------------------
# The saved list
# ----------------------------------------------------------------------
def test_load_drops_bad_entries_and_dump_caps_the_list() -> None:
    manager = ClaudeManager(lambda *_: None)
    good = {"id": "a" * 32, "session": SESSION, "title": "Hello\x07 there", "updated": "2026-01-01T00:00:00+00:00"}
    manager.load([good, {"id": "short", "session": SESSION}, {"id": "b" * 32, "session": "not-a-uuid"},
                  {"id": "c" * 32}, "junk", None, {**good, "id": 5}])
    assert [c["id"] for c in manager.chats()] == ["a" * 32]
    assert manager.chats()[0]["title"] == "Hello there"
    many = [{"id": f"{i:032x}", "session": SESSION_2, "title": f"t{i}", "updated": f"2026-01-{i % 28 + 1:02d}"}
            for i in range(MAX_CHATS_KEPT + 10)]
    manager.load(many)
    assert len(manager.dump()) == MAX_CHATS_KEPT
    manager.load("not a list")
    assert manager.dump() == []


def test_titles_are_the_first_line_and_short() -> None:
    assert clean_title("\n\n  First line\nsecond") == "First line"
    assert len(clean_title("w" * 500)) == 60 and clean_title("w" * 500).endswith("…")
    assert clean_title("   ") == ""


def test_forget_takes_a_chat_off_the_list(tmp_path: Path) -> None:
    h = Harness(tmp_path, [reply(delta("a"), result())])
    chat_id = h.send(None, "hi")["chat"]["id"]
    h.manager.forget(chat_id)
    assert h.manager.chats() == [] and h.manager.dump() == []
    with pytest.raises(ClaudeError):
        h.manager.forget(chat_id)


# ----------------------------------------------------------------------
# Reopening a chat
# ----------------------------------------------------------------------
def test_history_is_read_from_claude_codes_own_file(tmp_path: Path) -> None:
    home, cwd = tmp_path / "home", Path("C:/Users/Me/Desktop/VaultNotes")
    path = history_path(SESSION, cwd, home)
    assert path.parent.name == "C--Users-Me-Desktop-VaultNotes"
    path.parent.mkdir(parents=True)
    rows = [
        {"type": "queue-operation"},
        {"type": "user", "message": {"role": "user", "content": "Hello"}},
        {"type": "user", "isMeta": True, "message": {"role": "user", "content": "meta"}},
        {"type": "user", "message": {"role": "user", "content": "<system-reminder>x</system-reminder>"}},
        {"type": "assistant", "message": {"id": "m", "content": [{"type": "text", "text": "Hi!"}]}},
        {"type": "assistant", "message": {"id": "m", "content": [
            {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "a.md"}}]}},
        {"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "t1", "content": "body"}]}},
        {"type": "assistant", "isSidechain": True, "message": {"id": "s", "content": [{"type": "text", "text": "side"}]}},
        {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": "Thanks"}]}},
    ]
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\nnot json\n", encoding="utf-8")
    events = read_history(SESSION, cwd, home)
    assert [e["kind"] for e in events] == ["user", "text", "tool", "tool_result", "user"]
    assert events[0]["text"] == "Hello" and events[-1]["text"] == "Thanks"


def test_history_that_cannot_be_read_is_empty(tmp_path: Path) -> None:
    assert read_history(SESSION, tmp_path, tmp_path) == []
    assert read_history("../../etc/passwd", tmp_path, tmp_path) == []


# ----------------------------------------------------------------------
# Through the Bridge API
# ----------------------------------------------------------------------
class FakeWindow:
    def __init__(self, allow: bool = True) -> None:
        self.allow = allow
        self.asked = 0
        self.scripts: list[str] = []

    def create_confirmation_dialog(self, title: str, message: str) -> bool:
        self.asked += 1
        return self.allow

    def evaluate_js(self, script: str) -> None:
        self.scripts.append(script)


def make_api(tmp_path: Path, window: Any = None) -> Api:
    cfg = Config(settings_path=tmp_path / "settings.json")
    cfg.data["notes_root"] = str(tmp_path / "notes")
    cfg.save()
    cfg.ensure_folders()
    api = Api(config=cfg, app_dir=tmp_path / "appdata", drive_store=TokenStore(memory=True))
    api.set_window(window)
    return api


def saved(tmp_path: Path) -> dict[str, Any]:
    return json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))["claude"]


def test_the_claude_space_is_off_by_default(tmp_path: Path) -> None:
    cfg = Config(settings_path=tmp_path / "settings.json", auto_init_folders=False)
    assert cfg.data["claude"] == {"enabled": False, "chats": [], "projects": []}


def test_damaged_claude_settings_are_repaired(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"claude": {"enabled": "yes", "chats": "x"}}), encoding="utf-8")
    cfg = Config(settings_path=path, auto_init_folders=False)
    assert cfg.data["claude"] == {"enabled": False, "chats": [], "projects": []}


def test_update_settings_cannot_switch_it_on(tmp_path: Path) -> None:
    api = make_api(tmp_path, FakeWindow())
    assert api.update_settings({"claude": {"enabled": True}})["error"] == "invalid_settings"


def test_it_stays_off_until_the_native_dialog_says_yes(tmp_path: Path) -> None:
    window = FakeWindow(allow=False)
    api = make_api(tmp_path, window)
    api.claude._find = lambda: "claude"
    assert api.claude_state()["enabled"] is False
    assert api.claude_send(None, "hi")["error"] == "claude_off"
    assert api.claude_enable()["error"] == "cancelled" and window.asked == 1
    assert saved(tmp_path)["enabled"] is False
    window.allow = True
    assert api.claude_enable() == {"ok": True, "enabled": True}
    assert saved(tmp_path)["enabled"] is True
    assert api.claude_disable() == {"ok": True, "enabled": False}


def test_it_cannot_be_turned_on_without_claude_code(tmp_path: Path) -> None:
    api = make_api(tmp_path, FakeWindow())
    api.claude._find = lambda: None
    assert api.claude_enable()["error"] == "no_claude"
    assert api.claude_state()["available"] is False


def test_send_runs_in_the_notes_folder_and_keeps_the_encrypted_vault_out(tmp_path: Path) -> None:
    api = make_api(tmp_path, FakeWindow())
    h = Harness(tmp_path, [reply(delta("ok"), result())])
    api.claude = ClaudeManager(h._emit, api._claude_chats_changed, spawn=h._spawn, find=lambda: "claude")
    api.claude_enable()
    sent = api.claude_send(None, "Hello")
    assert sent["ok"] is True
    h.wait()
    argv, cwd, _ = h.spawned[0]
    assert cwd == str(api.config.notes_root)
    encrypted = api.config.vault_dir("encrypted").as_posix()
    assert argv[argv.index("--disallowedTools") + 1:] == [f"Read({encrypted}/**)", f"Edit({encrypted}/**)"]
    # The chat list reached settings.json: ids and titles, no messages.
    assert eventually(lambda: saved(tmp_path)["chats"])
    chats = saved(tmp_path)["chats"]
    assert [c["title"] for c in chats] == ["Hello"] and "ok" not in json.dumps(chats)
    assert api.claude_state()["chats"][0]["id"] == sent["chat"]["id"]


def test_a_restart_brings_the_list_back(tmp_path: Path) -> None:
    api = make_api(tmp_path, FakeWindow())
    h = Harness(tmp_path, [reply(delta("ok"), result())])
    api.claude = ClaudeManager(h._emit, api._claude_chats_changed, spawn=h._spawn, find=lambda: "claude")
    api.claude_enable()
    chat_id = api.claude_send(None, "Remember me")["chat"]["id"]
    h.wait()
    assert eventually(lambda: saved(tmp_path)["chats"])
    again = make_api(tmp_path, FakeWindow())
    assert [c["id"] for c in again.claude.chats()] == [chat_id]


def test_build_args_passes_only_listed_model_and_effort() -> None:
    argv = build_args("claude", session_id=None, allowed=[], denied=[], prompt="p", model="sonnet", effort="max")
    assert argv[argv.index("--model") + 1] == "sonnet" and argv[argv.index("--effort") + 1] == "max"
    odd = build_args("claude", session_id=None, allowed=[], denied=[], prompt="p", model="--evil", effort="huge")
    assert "--model" not in odd and "--effort" not in odd
    term = build_terminal_args("claude", command="/mcp", denied=[], prompt="p", model="haiku", effort="low")
    assert term[term.index("--model") + 1] == "haiku" and term[-2:] == ["--", "/mcp"]


def test_the_picked_model_and_effort_reach_the_command_and_survive_a_restart(tmp_path: Path) -> None:
    api = make_api(tmp_path, FakeWindow())
    h = Harness(tmp_path, [reply(delta("ok"), result())])
    api.claude = ClaudeManager(h._emit, api._claude_chats_changed, spawn=h._spawn, find=lambda: "claude")
    api.claude_enable()
    choice = api.claude_state()["choice"]
    assert (choice["model"], choice["effort"]) == ("opus", "high")
    assert [m["id"] for m in choice["models"]] == ["opus", "sonnet", "haiku", "fable"]
    assert api.claude_set_choice("sonnet", "xhigh")["choice"]["model"] == "sonnet"
    assert api.claude_set_choice("gpt", "high")["error"] == "invalid_input"
    assert api.claude_set_choice("haiku", "--x")["error"] == "invalid_input"
    assert (api.claude.model, api.claude.effort) == ("sonnet", "xhigh")
    api.claude_send(None, "Hello")
    h.wait()
    argv = h.spawned[0][0]
    assert argv[argv.index("--model") + 1] == "sonnet" and argv[argv.index("--effort") + 1] == "xhigh"
    assert (saved(tmp_path)["model"], saved(tmp_path)["effort"]) == ("sonnet", "xhigh")
    again = make_api(tmp_path, FakeWindow())
    assert (again.claude.model, again.claude.effort) == ("sonnet", "xhigh")


def test_a_damaged_saved_pick_falls_back_to_the_defaults(tmp_path: Path) -> None:
    manager = ClaudeManager(lambda *_: None)
    manager.load_choice({"model": "nope", "effort": "high"})
    assert (manager.model, manager.effort) == ("opus", "high")
    manager.load_choice("junk")
    assert (manager.model, manager.effort) == ("opus", "high")


def test_a_reply_can_not_pull_notes_in_through_links(tmp_path: Path) -> None:
    api = make_api(tmp_path, FakeWindow())
    html = api.render_chat("**bold** and [[Some Note]] and ![[Embedded]]")
    assert "<strong>bold</strong>" in html
    assert "data-note" not in html and "Embedded" in html  # plain text, no embed card
    assert api.render_chat(None) == "" or isinstance(api.render_chat(None), str)


def test_hostile_chat_ids_get_an_error_not_a_crash(tmp_path: Path) -> None:
    api = make_api(tmp_path, FakeWindow())
    api.claude_enable()
    for bad in (None, 0, "", [], {}, "../../x"):
        for call in (api.claude_stop, api.claude_forget, api.claude_history):
            assert call(bad).get("error"), call


# ----------------------------------------------------------------------
# The "Vertex ready" badge: PHI may go in AI-Notes only on Vertex with an
# encrypted AI-Notes.
# ----------------------------------------------------------------------
VERTEX_ENV = {"CLAUDE_CODE_USE_VERTEX": "1", "ANTHROPIC_VERTEX_PROJECT_ID": "dev-code-assist-464720"}


def set_vertex_env(monkeypatch: pytest.MonkeyPatch, env: dict[str, str]) -> None:
    for name in VERTEX_ENV:
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)


def test_vertex_ready_needs_vertex_and_an_encrypted_ai_notes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    api = make_api(tmp_path, FakeWindow())
    set_vertex_env(monkeypatch, VERTEX_ENV)
    vertex = api.claude_state()["vertex"]
    assert vertex["ready"] is True and vertex["vertex"] is True and vertex["ai_encrypted"] is True


def test_vertex_ready_is_off_outside_vertex(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    api = make_api(tmp_path, FakeWindow())
    set_vertex_env(monkeypatch, {})
    vertex = api.claude_state()["vertex"]
    assert vertex["ready"] is False and vertex["vertex"] is False and "no PHI" in vertex["reason"]
    set_vertex_env(monkeypatch, {**VERTEX_ENV, "ANTHROPIC_VERTEX_PROJECT_ID": "some-other-project"})
    assert api.claude_state()["vertex"]["ready"] is False


def test_vertex_ready_is_off_while_ai_notes_holds_plain_notes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    api = make_api(tmp_path, FakeWindow())
    set_vertex_env(monkeypatch, VERTEX_ENV)
    (api.config.ai_dir / "Leftover.md").write_text("# Leftover\n", encoding="utf-8")
    vertex = api.claude_state()["vertex"]
    assert vertex["ready"] is False and vertex["vertex"] is True and vertex["ai_encrypted"] is False


def test_vertex_ready_is_off_when_ai_notes_cannot_open(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    api = make_api(tmp_path, FakeWindow())
    set_vertex_env(monkeypatch, VERTEX_ENV)
    api.plain_stores["ai"] = UnavailableAIStore(api.config.ai_dir, "the key file is missing")
    assert api.claude_state()["vertex"]["ready"] is False


def test_the_chat_prompt_allows_phi_notes_only_when_vertex_ready(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    api = make_api(tmp_path, FakeWindow())
    h = Harness(tmp_path, [reply(delta("ok"), result()), reply(delta("ok"), result())])
    api.claude = ClaudeManager(h._emit, api._claude_chats_changed, spawn=h._spawn, find=lambda: "claude")
    api.claude_enable()

    def prompt_of(argv: list[str]) -> str:
        return argv[argv.index("--append-system-prompt") + 1]

    set_vertex_env(monkeypatch, {})
    api.claude_send(None, "Outside Vertex")
    h.wait()
    outside = prompt_of(h.spawned[0][0])
    assert "Never put PHI in a note." in outside and "Don't send PHI to Jira or Slack" in outside

    set_vertex_env(monkeypatch, VERTEX_ENV)
    api.claude_send(None, "On Vertex")
    assert eventually(lambda: len(h.spawned) == 2)
    prompt = prompt_of(h.spawned[1][0])
    assert "PHI may go in AI-Notes notes" in prompt and "Never put PHI in a note." not in prompt
    # BAA-covered places (InfoSec, Nov 2026): Jira, Slack DMs/private channels; never commits or code.
    assert "Jira tickets may hold the PHI" in prompt and "only in DMs and private channels" in prompt
    assert "Never put PHI in commits, code" in prompt and "not in Jira" not in prompt


# ----------------------------------------------------------------------
# Messages queued while Claude replies
# ----------------------------------------------------------------------
class GatedProcess(FakeProcess):
    """Prints ``before``, waits for :meth:`go` (or a kill), then prints ``after``."""

    def __init__(self, before: list[bytes], after: list[bytes]) -> None:
        self._gate = threading.Event()
        self._after = after
        super().__init__(before)

    def _out(self):
        yield from self._lines
        while not self._gate.wait(0.01):
            if self.killed:
                self.exited = True
                return
        yield from self._last(self._after)

    def go(self) -> None:
        self._gate.set()


def tool_round(tool_id: str = "t1") -> list[bytes]:
    return [
        assistant([{"type": "tool_use", "id": tool_id, "name": "Read", "input": {"file_path": "a.md"}}]),
        line({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": tool_id, "content": "x"}]}}),
    ]


def test_queue_files_are_taken_once_and_in_order(tmp_path: Path) -> None:
    folder = tmp_path / "q"
    first = claude_queue.enqueue(folder, "first")
    second = claude_queue.enqueue(folder, "second")
    assert claude_queue.waiting(folder) == {first, second}
    assert claude_queue.take_all(folder) == [(first, "first"), (second, "second")]
    assert claude_queue.take_all(folder) == [] and claude_queue.take(folder, first) is None
    assert claude_queue.take(folder, "../../etc") is None


def test_the_hook_hands_queued_text_to_claude(tmp_path: Path) -> None:
    folder = tmp_path / "q"
    claude_queue.enqueue(folder, "also check the Jira ticket")
    out = subprocess.run(
        [sys.executable, "-I", claude_queue.__file__, str(folder)],
        input=b'{"hook_event_name": "PostToolUse"}', capture_output=True, timeout=30,
    )
    assert out.returncode == 0
    data = json.loads(out.stdout)["hookSpecificOutput"]
    assert data["hookEventName"] == "PostToolUse"
    assert data["additionalContext"].endswith("also check the Jira ticket")
    assert claude_queue.waiting(folder) == set()
    # Nothing waiting (or no folder at all): no output, and never a failed tool call.
    empty = subprocess.run([sys.executable, "-I", claude_queue.__file__, str(tmp_path / "none")],
                           input=b"{}", capture_output=True, timeout=30)
    assert empty.returncode == 0 and empty.stdout == b""


def test_every_turn_registers_the_queue_hook(tmp_path: Path) -> None:
    argv = build_args("claude", session_id=None, allowed=[], denied=[], prompt="p", queue_folder=tmp_path / "q")
    hooks = json.loads(argv[argv.index("--settings") + 1])["hooks"]["PostToolUse"][0]["hooks"]
    assert hooks[0]["args"] == ["-I", Path(claude_queue.__file__).as_posix(), (tmp_path / "q").as_posix()]
    assert "--settings" not in build_args("claude", session_id=None, allowed=[], denied=[], prompt="p")
    h = Harness(tmp_path, [reply(delta("a"), result())])
    chat_id = h.send(None, "hi")["chat"]["id"]
    hooks = h.settings[0]["hooks"]["PostToolUse"][0]["hooks"]
    assert hooks[0]["args"][-1] == (h.queue_root / chat_id).as_posix()


def test_rules_go_in_a_settings_file_so_the_command_line_stays_short(tmp_path: Path) -> None:
    """Windows refuses a command line over 32,767 characters (WinError 206, shown as FileNotFoundError)."""
    file = tmp_path / "s" / "chat.json"
    rules = {f"Bash(az devops invoke --area git --resource pullRequests --route-parameters id={i} " + "x" * 400 + ")"
             for i in range(300)}
    argv = build_args("claude", session_id=None, allowed=rules, denied=["Read(C:/v/**)"], prompt="p",
                      queue_folder=tmp_path / "q", settings_file=file)
    assert "--allowedTools" not in argv
    assert len(subprocess.list2cmdline(argv)) < 2_000
    assert argv[argv.index("--settings") + 1] == str(file)
    saved = json.loads(file.read_text(encoding="utf-8"))
    assert saved["permissions"]["allow"] == sorted(rules)
    assert saved["hooks"]["PostToolUse"][0]["hooks"][0]["args"][-1] == (tmp_path / "q").as_posix()
    # The Encrypted-vault deny rules never move off the command line.
    assert argv[argv.index("--disallowedTools") + 1:] == ["Read(C:/v/**)"]
    assert not list(file.parent.glob("*.tmp"))


def test_a_long_always_list_still_starts_claude(tmp_path: Path) -> None:
    h = Harness(tmp_path, [reply(delta("a"), result())])
    h.manager.load_always([f"Edit(C:/notes/ai-notes/{i:03}-" + "n" * 200 + ".md)" for i in range(234)])
    chat_id = h.send(None, "hi")["chat"]["id"]
    argv = h.spawned[0][0]
    assert len(subprocess.list2cmdline(argv)) < 32_767 and "--allowedTools" not in argv
    assert len(h.settings[0]["permissions"]["allow"]) == 234
    file = h.manager.settings_root / f"{chat_id}.json"
    assert file.is_file() and file.parent == tmp_path / "claude-settings"
    h.manager.forget(chat_id)
    assert not file.exists()


def test_rules_fall_back_to_the_command_line_when_the_settings_file_cannot_be_written(tmp_path: Path) -> None:
    h = Harness(tmp_path, [reply(delta("a"), result())])
    (tmp_path / "claude-settings").write_text("a file where the folder should be", encoding="utf-8")
    h.manager.load_always(["Edit(C:/n/a.md)"])
    h.send(None, "hi")
    argv = h.spawned[0][0]
    assert argv[argv.index("--allowedTools") + 1:argv.index("--disallowedTools")] == ["Edit(C:/n/a.md)"]
    assert "hooks" in h.settings[0]


def test_a_message_the_hook_takes_is_reported_delivered(tmp_path: Path) -> None:
    proc = GatedProcess([delta("working")], [*tool_round(), delta("done"), result()])
    h = Harness(tmp_path, [proc])
    chat_id = h.send(None, "one", wait=False)["chat"]["id"]
    queue_id = h.manager.queue(chat_id, "and also this")["id"]
    # What Claude Code does after the tool call: run the hook.
    assert claude_queue.take_all(h.queue_root / chat_id) == [(queue_id, "and also this")]
    proc.go()
    h.wait()
    assert {"chat": chat_id, "kind": "queue_delivered", "ids": [queue_id]} in h.events
    assert len(h.spawned) == 1  # nothing left over to send


def test_a_message_left_over_goes_out_as_the_next_one(tmp_path: Path) -> None:
    proc = GatedProcess([delta("working")], [delta("done"), result()])
    h = Harness(tmp_path, [proc, reply(delta("ok"), result())])
    chat_id = h.send(None, "one", wait=False)["chat"]["id"]
    first = h.manager.queue(chat_id, "two")["id"]
    second = h.manager.queue(chat_id, "three")["id"]
    proc.go()
    assert eventually(lambda: len(h.spawned) == 2)
    assert {"chat": chat_id, "kind": "queue_sent", "ids": [first, second], "text": "two\n\nthree"} in h.events
    argv, _, nxt = h.spawned[1]
    assert eventually(lambda: nxt.stdin.data == user_line("two\n\nthree"))
    assert argv[argv.index("--resume") + 1] == SESSION
    assert eventually(lambda: not h.manager.chats()[0]["running"])


def test_after_a_stop_queued_messages_come_back(tmp_path: Path) -> None:
    proc = GatedProcess([delta("working")], [])
    h = Harness(tmp_path, [proc])
    chat_id = h.send(None, "one", wait=False)["chat"]["id"]
    queue_id = h.manager.queue(chat_id, "never mind")["id"]
    h.manager.stop(chat_id)
    assert eventually(lambda: any(e["kind"] == "queue_returned" for e in h.events))
    returned = next(e for e in h.events if e["kind"] == "queue_returned")
    assert returned["ids"] == [queue_id] and returned["text"] == "never mind"
    assert len(h.spawned) == 1


def test_unqueue_gives_the_text_back_unless_claude_has_it(tmp_path: Path) -> None:
    proc = GatedProcess([delta("working")], [result()])
    h = Harness(tmp_path, [proc])
    chat_id = h.send(None, "one", wait=False)["chat"]["id"]
    kept = h.manager.queue(chat_id, "take me back")["id"]
    taken = h.manager.queue(chat_id, "too late")["id"]
    assert h.manager.unqueue(chat_id, kept) == {"text": "take me back"}
    claude_queue.take(h.queue_root / chat_id, taken)  # the hook got there first
    with pytest.raises(ClaudeError) as exc:
        h.manager.unqueue(chat_id, taken)
    assert exc.value.code == "delivered"
    proc.go()
    h.wait()


def test_queue_through_the_api(tmp_path: Path) -> None:
    api = make_api(tmp_path, FakeWindow())
    proc = GatedProcess([delta("working")], [result()])
    h = Harness(tmp_path, [proc])
    api.claude = h.manager
    assert api.claude_queue("f" * 32, "hi")["error"] == "claude_off"
    api.claude_enable()
    chat_id = api.claude_send(None, "one")["chat"]["id"]
    queued = api.claude_queue(chat_id, "two")
    assert queued["ok"] is True
    assert api.claude_unqueue(chat_id, queued["id"]) == {"ok": True, "text": "two"}
    assert api.claude_unqueue(chat_id, queued["id"])["error"] == "delivered"
    proc.go()
    h.wait()


def test_queue_needs_a_running_reply_and_real_text(tmp_path: Path) -> None:
    h = Harness(tmp_path, [reply(delta("a"), result())])
    chat_id = h.send(None, "one")["chat"]["id"]
    with pytest.raises(ClaudeError) as exc:
        h.manager.queue(chat_id, "late")
    assert exc.value.code == "not_running"
    for bad in (None, "", "  ", "x" * (MAX_PROMPT_LENGTH + 1)):
        with pytest.raises(ClaudeError) as exc:
            h.manager.queue(chat_id, bad)
        assert exc.value.code == "invalid_input"
    with pytest.raises(ClaudeError) as exc:
        h.manager.queue("f" * 32, "hi")
    assert exc.value.code == "not_found"


# ----------------------------------------------------------------------
# Permission pop-ups: Claude waits while the user answers
# ----------------------------------------------------------------------
WRITE_REQ = {"tool_name": "Write", "input": {"file_path": "C:/n/a.md", "content": "x"}, "tool_use_id": "toolu_1"}


class AskingProcess(FakeProcess):
    """Prints ``before``, waits until ``gate`` is set (or it is killed), then prints ``after``."""

    def __init__(self, before: list[bytes], after: list[bytes], gate: threading.Event) -> None:
        self._before, self._after, self._gate = before, after, gate
        super().__init__([])

    def _out(self):
        yield from self._before
        while not self._gate.wait(0.02):
            if self._killed.is_set():
                self.exited = True
                return
        yield from self._last(self._after)


def tool_asks(folder: Path, request: dict[str, Any], timeout: float = 5) -> tuple[threading.Thread, dict[str, Any]]:
    """Play Claude Code's permission tool: ask, and keep the answer."""
    box: dict[str, Any] = {}

    def run() -> None:
        box["answer"] = claude_permit.ask(folder, request, timeout)
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, box


def first(h: Harness, kind: str) -> dict[str, Any]:
    assert eventually(lambda: any(e["kind"] == kind for e in h.events)), f"no {kind} event"
    return next(e for e in h.events if e["kind"] == kind)


def test_each_turn_registers_the_permission_tool(tmp_path: Path) -> None:
    argv = build_args("claude", session_id=None, allowed=[], denied=[], prompt="p", permit_folder=tmp_path / "p")
    server = json.loads(argv[argv.index("--mcp-config") + 1])["mcpServers"][claude_permit.SERVER_NAME]
    assert server["args"][:2] == ["-I", Path(claude_permit.__file__).as_posix()]
    assert server["args"][2:] == [(tmp_path / "p").as_posix(), "600"]
    assert argv[argv.index("--permission-prompt-tool") + 1] == claude_permit.PROMPT_TOOL
    plain = build_args("claude", session_id=None, allowed=[], denied=[], prompt="p")
    assert "--mcp-config" not in plain and "--permission-prompt-tool" not in plain


def test_the_built_app_runs_its_helpers_through_its_own_exe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No python.exe and no .py files in the built app: VaultNotes.exe takes a flag instead."""
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", r"C:\Apps\VaultNotes\VaultNotes.exe")
    argv = build_args("claude", session_id=None, allowed=[], denied=[], prompt="p",
                      permit_folder=tmp_path / "p", queue_folder=tmp_path / "q")
    server = json.loads(argv[argv.index("--mcp-config") + 1])["mcpServers"][claude_permit.SERVER_NAME]
    assert server["command"] == "C:/Apps/VaultNotes/VaultNotes.exe"
    assert server["args"] == ["--claude-permit", (tmp_path / "p").as_posix(), "600"]
    hook = json.loads(argv[argv.index("--settings") + 1])["hooks"]["PostToolUse"][0]["hooks"][0]
    assert hook["command"] == "C:/Apps/VaultNotes/VaultNotes.exe"
    assert hook["args"] == ["--claude-queue-hook", (tmp_path / "q").as_posix()]


def test_always_allow_saves_only_exact_rules_for_safe_tools(tmp_path: Path) -> None:
    assert always_rule(WRITE_REQ) == "Edit(C:/n/a.md)"
    assert always_rule({"tool_name": "PowerShell", "input": {"command": "git status"}}) == "PowerShell(git status)"
    assert always_rule({"tool_name": "PowerShell", "input": {"command": "a (b)"}}) is None  # not exact
    assert always_rule({"tool_name": "Task", "input": {"prompt": "x"}}) is None  # whole tool only
    read_tool = "mcp__atlassian__searchJiraIssuesUsingJql"
    assert always_rule({"tool_name": read_tool, "input": {}}) == read_tool
    for outward in ("mcp__plugin_slack_slack__slack_send_message", "mcp__atlassian__addOrEditJiraIssueComment",
                    "mcp__atlassian__executeWrite", "mcp__atlassian__transitionJiraIssue"):
        assert always_rule({"tool_name": outward, "input": {}}) is None, outward
    # The server name is not judged: "postman" is not "post".
    assert always_rule({"tool_name": "mcp__plugin_postman_postman__getCollections", "input": {}}) is not None
    vault = tmp_path / "vaults" / "encrypted"
    inside = {"tool_name": "Edit", "input": {"file_path": (vault / "x.md").as_posix()}}
    assert always_rule(inside, vault) is None


def test_names_folder_finds_full_and_relative_paths(tmp_path: Path) -> None:
    root = tmp_path / "notes"
    vault = root / "vaults" / "encrypted"
    assert names_folder({"command": f"type {vault}\\key.vnkey".replace("/", "\\")}, vault, root)
    assert names_folder({"command": "Get-ChildItem VAULTS\\Encrypted"}, vault, root)
    assert names_folder({"nested": {"paths": [f"{vault.as_posix()}/a.md"]}}, vault, root)
    assert not names_folder({"command": "Get-ChildItem vaults\\personal"}, vault, root)
    assert not names_folder({"command": "dir"}, vault, None)


def test_a_question_pops_up_and_always_allow_saves_the_exact_rule(tmp_path: Path) -> None:
    gate = threading.Event()
    h = Harness(tmp_path, [AskingProcess([message_start()], [result()], gate), reply(result())])
    chat_id = h.send(None, "write it", wait=False)["chat"]["id"]
    folder = h.permit_root / chat_id
    assert folder.is_dir()
    thread, box = tool_asks(folder, WRITE_REQ)
    ev = first(h, "permission")
    assert (ev["chat"], ev["tool"], ev["summary"], ev["always"], ev["timeout"]) == (chat_id, "Write", "C:/n/a.md", True, 600)
    assert ev["title"] == "write it"
    assert [a["id"] for a in h.manager.waiting_asks()] == [ev["id"]]
    assert h.manager.answer_permission(chat_id, ev["id"], "always") == {"always_changed": True}
    thread.join(3)
    assert box["answer"] == (True, "")
    assert h.manager.always_list() == ["Edit(C:/n/a.md)"]
    assert first(h, "permission_done")["ids"] == [ev["id"]]
    assert h.manager.waiting_asks() == []
    gate.set()
    h.wait()
    # Every later turn starts with it allowed, so Claude Code does not even ask.
    h.send(chat_id, "again")
    assert "Edit(C:/n/a.md)" in h.settings[1]["permissions"]["allow"]


def test_a_question_that_times_out_closes_its_pop_up_and_the_next_one_shows(tmp_path: Path) -> None:
    """2026-12-07: an unanswered pop-up timed out but stayed open, greyed out, and hid every later one."""
    gate = threading.Event()
    h = Harness(tmp_path, [AskingProcess([message_start()], [result()], gate)])
    chat_id = h.send(None, "write it", wait=False)["chat"]["id"]
    folder = h.permit_root / chat_id
    thread, box = tool_asks(folder, WRITE_REQ, timeout=0.3)
    ev = first(h, "permission")
    thread.join(3)
    assert box["answer"] == (False, claude_permit.DENIED_TIMEOUT)
    done = first(h, "permission_done")
    assert (done["ids"], done["choice"]) == ([ev["id"]], "timeout")
    assert h.manager.waiting_asks() == []
    # The turn goes on: its next question is shown and can still be answered.
    thread, box = tool_asks(folder, WRITE_REQ)
    assert eventually(lambda: len([e for e in h.events if e["kind"] == "permission"]) == 2)
    second = [e for e in h.events if e["kind"] == "permission"][1]
    assert [a["id"] for a in h.manager.waiting_asks()] == [second["id"]]
    h.manager.answer_permission(chat_id, second["id"], "once")
    thread.join(3)
    assert box["answer"] == (True, "")
    gate.set()
    h.wait()


def _miss_one(h: Harness) -> tuple[str, str]:
    """Start a chat whose one question times out; returns (chat id, ask id)."""
    chat_id = h.send(None, "write it", wait=False)["chat"]["id"]
    thread, box = tool_asks(h.permit_root / chat_id, WRITE_REQ, timeout=0.3)
    ev = first(h, "permission")
    thread.join(3)
    assert box["answer"] == (False, claude_permit.DENIED_TIMEOUT)
    assert first(h, "permission_done")["missed"] == 1
    return chat_id, ev["id"]


def test_a_timed_out_question_is_kept_in_the_missed_list(tmp_path: Path) -> None:
    """2026-12-07: Juan wanted a button to see the questions he missed and answer them after all."""
    gate = threading.Event()
    h = Harness(tmp_path, [AskingProcess([message_start()], [result()], gate)])
    chat_id, ask_id = _miss_one(h)
    [item] = h.manager.missed_list()
    assert item["id"] == ask_id and item["chat"] == chat_id
    assert (item["tool"], item["summary"], item["running"]) == ("Write", "C:/n/a.md", True)
    assert "denial" not in item  # tool input stays in Python
    gate.set()
    h.wait()
    assert h.manager.missed_list()[0]["running"] is False  # still there once the reply ended


def test_allow_a_missed_question_allows_it_in_its_chat_and_asks_claude_to_redo_it(tmp_path: Path) -> None:
    gate = threading.Event()
    h = Harness(tmp_path, [AskingProcess([message_start()], [result()], gate), reply(delta("done"), result())])
    _, ask_id = _miss_one(h)
    gate.set()
    h.wait()
    h._done.clear()
    out = h.manager.answer_missed(ask_id, "allow", cwd=h.root, encrypted_dir=h.encrypted, notes_root=h.root)
    h.wait()
    assert (out["missed"], out["queued"]) == (0, False)
    argv, _, proc = h.spawned[1]
    assert argv[argv.index("--resume") + 1] == SESSION
    assert "Edit(C:/n/a.md)" in h.settings[1]["permissions"]["allow"]
    assert b"I have now allowed this" in proc.stdin.data and b"C:/n/a.md" in proc.stdin.data
    assert h.manager.missed_list() == []


def test_allow_a_missed_question_while_the_chat_still_replies_queues_it(tmp_path: Path) -> None:
    gate = threading.Event()
    h = Harness(tmp_path, [AskingProcess([message_start()], [result()], gate)])
    chat_id, ask_id = _miss_one(h)
    out = h.manager.answer_missed(ask_id, "allow", cwd=h.root, encrypted_dir=h.encrypted, notes_root=h.root)
    assert out["queued"] is True and out["id"]
    # The same request asked again in this turn is allowed without a pop-up.
    thread, box = tool_asks(h.permit_root / chat_id, WRITE_REQ)
    thread.join(3)
    assert box["answer"] == (True, "")
    gate.set()
    h.wait()


def test_dismiss_a_missed_question_and_unknown_ids(tmp_path: Path) -> None:
    gate = threading.Event()
    h = Harness(tmp_path, [AskingProcess([message_start()], [result()], gate)])
    chat_id, ask_id = _miss_one(h)
    kw = {"cwd": h.root, "encrypted_dir": h.encrypted, "notes_root": h.root}
    with pytest.raises(ClaudeError) as err:
        h.manager.answer_missed(ask_id, "maybe", **kw)
    assert err.value.code == "invalid_input"
    assert h.manager.answer_missed(ask_id, "dismiss", **kw) == {"missed": 0}
    with pytest.raises(ClaudeError) as err:
        h.manager.answer_missed(ask_id, "allow", **kw)
    assert err.value.code == "not_found"
    assert "Edit(C:/n/a.md)" not in h.manager._chats[chat_id].allowed
    gate.set()
    h.wait()


def test_missed_questions_of_a_removed_chat_drop_out(tmp_path: Path) -> None:
    gate = threading.Event()
    h = Harness(tmp_path, [AskingProcess([message_start()], [result()], gate)])
    chat_id, _ = _miss_one(h)
    gate.set()
    h.wait()
    h.manager.forget(chat_id)
    assert h.manager.missed_list() == []


def test_the_missed_list_keeps_only_the_newest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(claude_chat, "MAX_MISSED", 2)
    h = Harness(tmp_path, [])
    chat = claude_chat._Chat("c" * 32, "t")
    h.manager._chats[chat.id] = chat
    with h.manager._lock:
        for i in range(3):
            h.manager._remember_missed(chat, f"{i}-0000000{i}", WRITE_REQ)
    assert [m["id"] for m in h.manager.missed_list()] == ["2-00000002", "1-00000001"]


# ----------------------------------------------------------------------
# "Always allow" a folder or a command prefix
# ----------------------------------------------------------------------
HOME = Path("C:/Users/me")


@pytest.mark.parametrize(("command", "prefix"), [
    ("git diff fd02ff94a 37d4c0185 -- a.tf", ["git", "diff"]),
    ("git log --oneline -5", ["git", "log"]),
    ("az repos pr show --id 27329 -o json", ["az", "repos", "pr", "show"]),
    ("npm run build", ["npm", "run", "build"]),
    ("ls -la Downloads/", ["ls"]),
    ("tasklist /FI x", ["tasklist"]),
])
def test_a_simple_command_gets_a_program_and_subcommand_prefix(command: str, prefix: list[str]) -> None:
    assert command_prefix(command) == prefix


@pytest.mark.parametrize("command", [
    "cd /c/repo && git status",          # joined
    "git log | head",                    # piped
    "git status; rm -rf x",
    "echo hi > out.txt",                 # redirected
    "git log $(rm x)",                   # substituted
    "git log `rm x`",
    "git log (Remove-Item x)",           # PowerShell runs a bracketed argument
    "rm -rf build",                      # deletes
    "python -c 'print(1)'",              # runs any code
    "Remove-Item x",
    "curl https://example.com",          # reaches out
    "git push origin main",              # pushes
    "git reset --hard",                  # undoes work
    "gh pr create --fill",               # posts
    "az devops invoke --http-method POST",
    "./build.sh",                        # a path, not a program name
    "C:/tools/x.exe run",
    "",
])
def test_no_prefix_for_joined_dangerous_or_outward_commands(command: str) -> None:
    assert command_prefix(command) is None


def test_wide_rule_for_a_file_in_a_repo_is_the_repo(tmp_path: Path) -> None:
    repo = tmp_path / "repos" / "app"
    (repo / ".git").mkdir(parents=True)
    (repo / "src" / "ui").mkdir(parents=True)
    req = {"tool_name": "Edit", "input": {"file_path": (repo / "src" / "ui" / "a.js").as_posix()}}
    rule, label = wide_rule(req, home=HOME)
    assert rule == f"Edit({repo.as_posix()}/**)"
    assert label == f"Always allow edits in {repo.as_posix()}"
    loose = tmp_path / "scratch" / "t1"
    loose.mkdir(parents=True)
    req = {"tool_name": "Write", "input": {"file_path": (loose / "n.md").as_posix()}}
    assert wide_rule(req, home=HOME)[0] == f"Edit({loose.as_posix()}/**)"


def test_wide_rule_for_a_command_is_its_prefix() -> None:
    req = {"tool_name": "Bash", "input": {"command": "git diff a1b2 c3d4"}}
    assert wide_rule(req, home=HOME) == ("Bash(git diff:*)", "Always allow git diff …")
    req = {"tool_name": "PowerShell", "input": {"command": "Get-ChildItem C:/x"}}
    assert wide_rule(req, home=HOME) == ("PowerShell(Get-ChildItem:*)", "Always allow Get-ChildItem …")
    assert wide_rule({"tool_name": "Bash", "input": {"command": "a && b"}}, home=HOME) is None
    assert wide_rule({"tool_name": "WebFetch", "input": {"url": "https://x.org"}}, home=HOME) is None
    assert wide_rule({"tool_name": "Edit", "input": "nope"}, home=HOME) is None


@pytest.mark.parametrize("folder", [
    "C:/", "C:/Users", "C:/Users/me",               # a drive root, the home folder and above
    "C:/Users/me/.claude", "C:/Users/me/.claude/skills",
    "C:/repo/.git/hooks", "C:/Users/me/.ssh/keys",
    "C:/Users/me/AppData/Roaming/VaultNotes", "C:/Users/me/AppData/Local/VaultNotes",
    "C:/notes", "C:/notes/vaults", "C:/notes/vaults/encrypted/sub",  # holds or is in the Encrypted vault
    "C:/a/../Users/me/.claude", "relative/folder",
])
def test_folder_rules_are_refused_where_they_would_reach_too_far(folder: str) -> None:
    assert folder_ok(folder, "C:/notes/vaults/encrypted", HOME) is False


@pytest.mark.parametrize("folder", [
    "C:/Users/me/repos/vaultnotes", "C:/Users/me/scratch/notes", "C:/Users/me/AppData/Local/Temp/di3632",
    "C:/notes/vaults/ai-notes",
])
def test_folder_rules_are_fine_for_ordinary_work_folders(folder: str) -> None:
    assert folder_ok(folder, "C:/notes/vaults/encrypted", HOME) is True


def test_wide_rules_are_never_offered_for_the_encrypted_vault_or_home(tmp_path: Path) -> None:
    vault = tmp_path / "notes" / "vaults" / "encrypted"
    vault.mkdir(parents=True)
    req = {"tool_name": "Edit", "input": {"file_path": (vault / "x.md").as_posix()}}
    assert wide_rule(req, vault, home=HOME) is None
    req = {"tool_name": "Edit", "input": {"file_path": "C:/Users/me/notes.txt"}}
    assert wide_rule(req, home=HOME) is None  # the folder would be the home folder
    req = {"tool_name": "Edit", "input": {"file_path": "C:/Users/me/.claude/settings.json"}}
    assert wide_rule(req, home=HOME) is None


def test_wide_covers_matches_files_below_the_folder_and_commands_with_the_prefix() -> None:
    rules = ["Edit(C:/Users/me/repos/app/**)", "Bash(git diff:*)", "Edit(C:/n/a.md)"]

    def edit(path: str) -> dict[str, Any]:
        return {"tool_name": "Edit", "input": {"file_path": path}}

    def bash(command: str) -> dict[str, Any]:
        return {"tool_name": "Bash", "input": {"command": command}}

    assert wide_covers(rules, edit("C:/Users/me/repos/app/src/a.py"), home=HOME)
    assert wide_covers(rules, edit("c:/users/me/REPOS/app/b.py"), home=HOME)  # Windows paths ignore case
    assert not wide_covers(rules, edit("C:/Users/me/repos/app2/a.py"), home=HOME)
    assert not wide_covers(rules, edit("C:/Users/me/repos/app/../../.claude/settings.json"), home=HOME)
    assert not wide_covers(rules, edit("C:/Users/me/repos/app/.claude/settings.local.json"), home=HOME)
    assert not wide_covers(rules, edit("C:/Users/me/repos/app/.git/config"), home=HOME)
    assert wide_covers(rules, bash("git diff HEAD~1 -- a.py"), home=HOME)
    assert not wide_covers(rules, bash("git diff && rm -rf /"), home=HOME)
    assert not wide_covers(rules, bash("git push"), home=HOME)
    assert not wide_covers(rules, {"tool_name": "PowerShell", "input": {"command": "git diff"}}, home=HOME)
    # A hand-edited settings.json cannot widen anything.
    assert not wide_covers(["Edit(C:/**)", "Edit(C:/Users/me/**)"], edit("C:/Users/me/x/a.py"), home=HOME)
    assert not wide_covers(["Bash(rm:*)", "Bash(git diff main:*)"], bash("rm -rf x"), home=HOME)
    assert not wide_covers(["Edit(C:/notes/**)"], edit("C:/notes/vaults/encrypted/x.md"),
                           "C:/notes/vaults/encrypted", home=HOME)


def test_always_allow_a_folder_saves_one_rule_that_answers_later_questions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # tmp_path is under %TEMP% (scratch) and a plain Read is safe: switch the safe-call
    # policy off so the pop-up this test is about still shows.
    monkeypatch.setattr(juno_policy, "auto_allow", lambda *a, **k: False)
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    write = {"tool_name": "Write", "input": {"file_path": (repo / "a.md").as_posix(), "content": "x"},
             "tool_use_id": "toolu_1"}
    gate = threading.Event()
    h = Harness(tmp_path, [AskingProcess([message_start()], [result()], gate), reply(result())])
    chat_id = h.send(None, "write it", wait=False)["chat"]["id"]
    folder = h.permit_root / chat_id
    thread, box = tool_asks(folder, write)
    ev = first(h, "permission")
    assert ev["wide"] == f"Always allow edits in {repo.as_posix()}"
    assert h.manager.answer_permission(chat_id, ev["id"], "wide") == {"always_changed": True}
    thread.join(3)
    assert box["answer"] == (True, "")
    assert h.manager.always_list() == [f"Edit({repo.as_posix()}/**)"]
    # Another file in the repo, later in the same reply: no pop-up.
    h.events.clear()
    other = {**write, "input": {"file_path": (repo / "src" / "b.md").as_posix(), "content": "y"},
             "tool_use_id": "toolu_2"}
    thread, box = tool_asks(folder, other)
    thread.join(3)
    assert box["answer"] == (True, "")
    assert "permission" not in h.kinds()
    gate.set()
    h.wait()
    # The folder rule never goes to Claude Code: only VaultNotes matches it.
    h.send(chat_id, "again")
    assert "permissions" not in h.settings[1]
    assert "--allowedTools" not in h.spawned[1][0]


def test_wide_cannot_be_picked_when_no_wide_rule_is_offered(tmp_path: Path) -> None:
    gate = threading.Event()
    h = Harness(tmp_path, [AskingProcess([message_start()], [result()], gate)])
    chat_id = h.send(None, "run", wait=False)["chat"]["id"]
    joined = {"tool_name": "Bash", "input": {"command": "cd x && make"}, "tool_use_id": "t1"}
    thread, box = tool_asks(h.permit_root / chat_id, joined)
    ev = first(h, "permission")
    assert ev["wide"] is None
    with pytest.raises(ClaudeError) as exc:
        h.manager.answer_permission(chat_id, ev["id"], "wide")
    assert exc.value.code == "not_allowed"
    h.manager.answer_permission(chat_id, ev["id"], "once")
    thread.join(3)
    assert box["answer"] == (True, "")
    gate.set()
    h.wait()


def test_allow_for_the_chat_answers_the_next_question_without_a_pop_up(tmp_path: Path) -> None:
    gate = threading.Event()
    h = Harness(tmp_path, [AskingProcess([message_start()], [result()], gate)])
    chat_id = h.send(None, "run things", wait=False)["chat"]["id"]
    folder = h.permit_root / chat_id
    ps = {"tool_name": "PowerShell", "input": {"command": "git status"}, "tool_use_id": "toolu_1"}
    thread, box = tool_asks(folder, ps)
    ev = first(h, "permission")
    assert ev["chat_rule"] is True
    assert h.manager.answer_permission(chat_id, ev["id"], "chat") == {"always_changed": False}
    thread.join(3)
    assert box["answer"] == (True, "")
    h.events.clear()
    thread, box = tool_asks(folder, {**ps, "input": {"command": "git log"}, "tool_use_id": "toolu_2"})
    thread.join(3)
    assert box["answer"] == (True, "")
    assert "permission" not in h.kinds()
    assert h.manager.always_list() == []  # this chat only
    gate.set()
    h.wait()


def test_allow_once_asks_again_next_time(tmp_path: Path) -> None:
    gate = threading.Event()
    h = Harness(tmp_path, [AskingProcess([message_start()], [result()], gate)])
    chat_id = h.send(None, "write", wait=False)["chat"]["id"]
    folder = h.permit_root / chat_id
    thread, box = tool_asks(folder, WRITE_REQ)
    h.manager.answer_permission(chat_id, first(h, "permission")["id"], "once")
    thread.join(3)
    assert box["answer"] == (True, "")
    h.events.clear()
    tool_asks(folder, {**WRITE_REQ, "tool_use_id": "toolu_2"})
    assert first(h, "permission")["tool"] == "Write"
    gate.set()
    h.wait()


def test_deny_passes_the_note_on_and_leaves_no_card(tmp_path: Path) -> None:
    gate = threading.Event()
    denial = {"tool_name": "Write", "tool_use_id": "toolu_1", "tool_input": WRITE_REQ["input"]}
    h = Harness(tmp_path, [AskingProcess([message_start()], [result(permission_denials=[denial])], gate)])
    chat_id = h.send(None, "write", wait=False)["chat"]["id"]
    thread, box = tool_asks(h.permit_root / chat_id, WRITE_REQ)
    ev = first(h, "permission")
    h.manager.answer_permission(chat_id, ev["id"], "deny", "Use AI-Notes\ninstead.")
    thread.join(3)
    allowed, message = box["answer"]
    assert allowed is False and message.endswith("Their note: Use AI-Notes instead.")
    gate.set()
    h.wait()
    assert first(h, "done")["denials"] == []  # already refused in the pop-up


def test_the_encrypted_vault_is_refused_without_asking(tmp_path: Path) -> None:
    gate = threading.Event()
    h = Harness(tmp_path, [AskingProcess([message_start()], [result()], gate)])
    chat_id = h.send(None, "look", wait=False)["chat"]["id"]
    sneaky = {"tool_name": "PowerShell", "input": {"command": "Get-ChildItem vaults\\encrypted"}, "tool_use_id": "t9"}
    thread, box = tool_asks(h.permit_root / chat_id, sneaky)
    thread.join(3)
    allowed, message = box["answer"]
    assert allowed is False and "Encrypted vault" in message
    auto = first(h, "permission_auto")
    assert auto["tool"] == "PowerShell" and "Encrypted vault" in auto["message"]
    assert "permission" not in h.kinds()
    gate.set()
    h.wait()


def test_a_juno_chat_runs_safe_tools_without_asking_but_not_risky_ones(tmp_path: Path) -> None:
    gate = threading.Event()
    h = Harness(tmp_path, [AskingProcess([message_start()], [result()], gate)])
    chat_id = h.send(None, "Juno · Tim in #support", wait=False, context="From: Tim (U1)")["chat"]["id"]
    folder = h.permit_root / chat_id
    read = {"tool_name": "Bash", "input": {"command": "cat notes.md | grep -i juno | head -5"}, "tool_use_id": "t1"}
    thread, box = tool_asks(folder, read)
    thread.join(3)
    assert box["answer"] == (True, "")
    post = {"tool_name": "mcp__plugin_slack_slack__slack_send_message", "input": {"channel_id": "C1", "message": "hi"},
            "tool_use_id": "t2"}
    thread, box = tool_asks(folder, post)
    thread.join(3)
    assert box["answer"] == (True, "")
    assert "permission" not in h.kinds()
    tool_asks(folder, {"tool_name": "Bash", "input": {"command": "git push origin main"}, "tool_use_id": "t3"})
    assert first(h, "permission")["tool"] == "Bash"
    gate.set()
    h.wait()


def test_an_ordinary_chat_runs_safe_tools_but_asks_for_slack_posts_and_risky_ones(tmp_path: Path) -> None:
    gate = threading.Event()
    h = Harness(tmp_path, [AskingProcess([message_start()], [result()], gate)])
    chat_id = h.send(None, "look", wait=False)["chat"]["id"]
    folder = h.permit_root / chat_id
    # the 2026-12-09 pop-up: a notes.py list piped into grep
    read = {"tool_name": "Bash", "tool_use_id": "t1", "input": {"command": (
        "cd C:/Users/JuanNunez/repos/vaultnotes && .venv/Scripts/python notes.py --root "
        "'C:\\Users\\JuanNunez\\Desktop\\VaultNotes' list ai | grep -i -E \"3696|playbook\"")}}
    thread, box = tool_asks(folder, read)
    thread.join(3)
    assert box["answer"] == (True, "")
    assert "permission" not in h.kinds()
    tool_asks(folder, {"tool_name": "mcp__plugin_slack_slack__slack_send_message",
                       "input": {"channel_id": "C1", "message": "hi"}, "tool_use_id": "t2"})
    assert first(h, "permission")["tool"] == "mcp__plugin_slack_slack__slack_send_message"
    gate.set()
    h.wait()


def test_an_ordinary_chat_still_asks_for_a_risky_shell_command(tmp_path: Path) -> None:
    gate = threading.Event()
    h = Harness(tmp_path, [AskingProcess([message_start()], [result()], gate)])
    chat_id = h.send(None, "look", wait=False)["chat"]["id"]
    tool_asks(h.permit_root / chat_id, {"tool_name": "Bash", "input": {"command": "git push origin main"},
                                        "tool_use_id": "t1"})
    assert first(h, "permission")["tool"] == "Bash"
    gate.set()
    h.wait()


def test_a_pasted_picture_is_read_without_asking_and_nothing_else_is(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # tmp_path is under %TEMP% (scratch) and a plain Read is safe: switch the safe-call
    # policy off so the pop-up this test is about still shows.
    monkeypatch.setattr(juno_policy, "auto_allow", lambda *a, **k: False)
    gate = threading.Event()
    h = Harness(tmp_path, [AskingProcess([message_start()], [result()], gate)])
    h.manager.paste_root = tmp_path / "paste"
    chat_id = h.send(None, "look", wait=False)["chat"]["id"]
    folder = h.permit_root / chat_id
    pasted = str(tmp_path / "paste" / "paste-20261206-013000-1a2b3c4d.png")
    thread, box = tool_asks(folder, {"tool_name": "Read", "input": {"file_path": pasted}, "tool_use_id": "t1"})
    thread.join(3)
    assert box["answer"] == (True, "")
    assert "permission" not in h.kinds()
    # Same name one folder down: not ours, so the user is asked.
    elsewhere = str(tmp_path / "paste" / "sub" / "paste-20261206-013000-1a2b3c4d.png")
    tool_asks(folder, {"tool_name": "Read", "input": {"file_path": elsewhere}, "tool_use_id": "t2"})
    assert first(h, "permission")["tool"] == "Read"
    gate.set()
    h.wait()


def test_an_open_question_is_refused_when_the_process_ends(tmp_path: Path) -> None:
    gate = threading.Event()
    h = Harness(tmp_path, [AskingProcess([message_start()], [result()], gate)])
    chat_id = h.send(None, "write", wait=False)["chat"]["id"]
    folder = h.permit_root / chat_id
    thread, box = tool_asks(folder, WRITE_REQ)
    ev = first(h, "permission")
    gate.set()
    h.wait()
    # The reply's end leaves it (an agent may still be asking); the process's end takes it away.
    assert first(h, "done")["asks_gone"] == []
    assert eventually(lambda: {"chat": chat_id, "kind": "permission_done", "ids": [ev["id"]], "choice": "gone"}
                      in h.events)
    thread.join(3)
    assert box["answer"] == (False, claude_permit.DENIED_GONE)
    assert not folder.exists()
    with pytest.raises(ClaudeError) as exc:
        h.manager.answer_permission(chat_id, ev["id"], "once")
    assert exc.value.code == "not_found"


def test_answers_that_cannot_be_given_leave_the_question_waiting(tmp_path: Path) -> None:
    gate = threading.Event()
    h = Harness(tmp_path, [AskingProcess([message_start()], [result()], gate)])
    chat_id = h.send(None, "post", wait=False)["chat"]["id"]
    slack = {"tool_name": "mcp__plugin_slack_slack__slack_send_message", "input": {"text": "hi"}, "tool_use_id": "t1"}
    thread, box = tool_asks(h.permit_root / chat_id, slack)
    ev = first(h, "permission")
    assert ev["always"] is False
    for choice, code in (("always", "not_allowed"), ("forever", "invalid_input")):
        with pytest.raises(ClaudeError) as exc:
            h.manager.answer_permission(chat_id, ev["id"], choice)
        assert exc.value.code == code
    with pytest.raises(ClaudeError) as exc:
        h.manager.answer_permission(chat_id, "1-0000000a", "once")
    assert exc.value.code == "not_found"
    h.manager.answer_permission(chat_id, ev["id"], "once")  # still waiting, so this works
    thread.join(3)
    assert box["answer"] == (True, "")
    gate.set()
    h.wait()


def test_saved_rules_are_checked_when_loaded() -> None:
    manager = ClaudeManager(lambda *_: None)
    manager.load_always(["Edit(C:/n/a.md)", "PowerShell(git status)", "mcp__x__y", "", 5, "--evil", "a" * 3000])
    assert manager.always_list() == ["Edit(C:/n/a.md)", "mcp__x__y", "PowerShell(git status)"]
    manager.load_always("nope")
    assert manager.always_list() == []


def test_always_rules_are_saved_listed_removed_and_survive_a_restart(tmp_path: Path) -> None:
    api = make_api(tmp_path, FakeWindow())
    gate = threading.Event()
    h = Harness(tmp_path, [AskingProcess([message_start()], [result()], gate)])
    api.claude = ClaudeManager(h._emit, api._claude_chats_changed, spawn=h._spawn, find=lambda: "claude",
                               permit_root=h.permit_root)
    api.claude_enable()
    chat_id = api.claude_send(None, "write")["chat"]["id"]
    thread, box = tool_asks(h.permit_root / chat_id, WRITE_REQ)
    ev = first(h, "permission")
    assert [a["id"] for a in api.claude_state()["asks"]] == [ev["id"]]
    assert api.claude_permission(chat_id, ev["id"], "always") == {"ok": True}
    thread.join(3)
    assert saved(tmp_path)["always"] == ["Edit(C:/n/a.md)"]
    assert api.claude_always() == {"ok": True, "rules": ["Edit(C:/n/a.md)"]}
    gate.set()
    h.wait()
    assert eventually(lambda: saved(tmp_path)["chats"])  # the reply's own save is done
    again = make_api(tmp_path, FakeWindow())
    assert again.claude.always_list() == ["Edit(C:/n/a.md)"]
    assert again.claude_always_remove("Edit(C:/n/a.md)") == {"ok": True, "rules": []}
    assert saved(tmp_path)["always"] == []
    assert again.claude_always_remove("Edit(C:/n/a.md)")["error"] == "not_found"
    # The page cannot write rules any other way.
    assert again.update_settings({"claude": {"always": ["PowerShell"]}})["error"] == "invalid_settings"
    assert again.claude_permission(chat_id, "1-0000000a", "once")["error"] == "not_found"


# ----------------------------------------------------------------------
# Projects: a name and instructions that every chat in it starts with
# ----------------------------------------------------------------------
def test_a_new_chat_in_a_project_gets_its_instructions(tmp_path: Path) -> None:
    h = Harness(tmp_path, [reply(delta("a"), result()), reply(delta("b"), result()), reply(delta("c"), result())])
    project = h.manager.save_project(None, "  Data ingest  ", "Answer in Spanish.\r\nUse ticket titles.")
    assert project["name"] == "Data ingest" and project["instructions"] == "Answer in Spanish.\nUse ticket titles."
    chat_id = h.manager.send(None, "hi", cwd=h.root, encrypted_dir=h.encrypted, notes_root=h.root,
                             project_id=project["id"])["chat"]["id"]
    h.wait()
    prompt = h.spawned[0][0][h.spawned[0][0].index("--append-system-prompt") + 1]
    assert prompt.startswith("You are running in the Claude space")  # the app's rules come first
    assert 'project "Data ingest"' in prompt and "Answer in Spanish." in prompt
    assert h.manager.chats()[0]["project"] == project["id"]
    assert h.manager.projects()[0]["chats"] == 1
    # The next message in that chat keeps the project, even without naming it.
    h.send(chat_id, "again")
    assert "Answer in Spanish." in h.spawned[1][0][h.spawned[1][0].index("--append-system-prompt") + 1]
    # A chat outside the project gets no instructions.
    h.send(None, "plain")
    assert "Answer in Spanish." not in h.spawned[2][0][h.spawned[2][0].index("--append-system-prompt") + 1]


def test_editing_a_project_changes_the_next_message(tmp_path: Path) -> None:
    h = Harness(tmp_path, [reply(delta("a"), result()), reply(delta("b"), result())])
    project = h.manager.save_project(None, "P", "Old rule.")
    chat_id = h.manager.send(None, "hi", cwd=h.root, encrypted_dir=h.encrypted, notes_root=h.root,
                             project_id=project["id"])["chat"]["id"]
    h.wait()
    h.manager.save_project(project["id"], "P2", "New rule.")
    h.send(chat_id, "again")
    prompt = h.spawned[1][0][h.spawned[1][0].index("--append-system-prompt") + 1]
    assert "New rule." in prompt and "Old rule." not in prompt and 'project "P2"' in prompt


def test_project_input_is_checked(tmp_path: Path) -> None:
    h = Harness(tmp_path, [])
    with pytest.raises(ClaudeError):
        h.manager.save_project(None, "   ", "")
    with pytest.raises(ClaudeError):
        h.manager.save_project(None, "P", "x" * 8_001)
    with pytest.raises(ClaudeError):
        h.manager.save_project("f" * 32, "P", "")
    with pytest.raises(ClaudeError):
        h.manager.delete_project("f" * 32)
    with pytest.raises(ClaudeError):
        h.manager.send(None, "hi", cwd=h.root, encrypted_dir=h.encrypted, notes_root=h.root, project_id="f" * 32)
    assert h.spawned == [] and h.manager.chats() == []
    assert h.manager.save_project(None, "Bell\x07 name", "keep\ttabs\x00")["instructions"] == "keep\ttabs"


def test_deleting_a_project_keeps_its_chats(tmp_path: Path) -> None:
    h = Harness(tmp_path, [reply(delta("a"), result())])
    project = h.manager.save_project(None, "P", "rule")
    h.manager.send(None, "hi", cwd=h.root, encrypted_dir=h.encrypted, notes_root=h.root, project_id=project["id"])
    h.wait()
    h.manager.delete_project(project["id"])
    assert h.manager.projects() == []
    assert len(h.manager.chats()) == 1 and h.manager.chats()[0]["project"] is None
    assert "project" not in h.manager.dump()[0]


def test_projects_survive_a_restart_and_bad_entries_are_dropped(tmp_path: Path) -> None:
    api = make_api(tmp_path, FakeWindow())
    h = Harness(tmp_path, [reply(delta("ok"), result())])
    api.claude = ClaudeManager(h._emit, api._claude_chats_changed, spawn=h._spawn, find=lambda: "claude")
    api.claude_enable()
    project = api.claude_project_save(None, "Tickets", "Use the title style.")["project"]
    chat_id = api.claude_send(None, "Hello", project["id"])["chat"]["id"]
    h.wait()
    assert eventually(lambda: saved(tmp_path)["chats"])
    assert saved(tmp_path)["projects"][0]["name"] == "Tickets"
    again = make_api(tmp_path, FakeWindow())
    assert [p["id"] for p in again.claude.projects()] == [project["id"]]
    assert again.claude.chats()[0]["id"] == chat_id and again.claude.chats()[0]["project"] == project["id"]
    assert again.claude_state()["projects"][0]["chats"] == 1
    # Deleting it through the Api leaves the chat, out of the project.
    out = again.claude_project_delete(project["id"])
    assert out["projects"] == [] and out["chats"][0]["project"] is None

    manager = ClaudeManager(lambda *_: None)
    manager.load_projects([{"id": "a" * 32, "name": "Ok"}, {"id": "short", "name": "x"}, {"id": "b" * 32, "name": ""},
                           "junk", {"id": "c" * 32, "name": 5}])
    assert [p["id"] for p in manager.projects()] == ["a" * 32]
    manager.load([{"id": "d" * 32, "session": SESSION, "title": "t", "project": "e" * 32}])
    assert manager.chats()[0]["project"] is None  # its project is not there


def test_projects_need_the_claude_space_on(tmp_path: Path) -> None:
    api = make_api(tmp_path, FakeWindow())
    assert api.claude_project_save(None, "P", "")["error"] == "claude_off"
    assert api.claude_state()["projects"] == []


# ----------------------------------------------------------------------
# One open process per chat: agents keep working between messages
# ----------------------------------------------------------------------
def init_line() -> bytes:
    return line({"type": "system", "subtype": "init", "session_id": SESSION})


def task_line(subtype: str, task_id: str = "a1", **extra: Any) -> bytes:
    return line({"type": "system", "subtype": subtype, "task_id": task_id, "session_id": SESSION, **extra})


class LiveProcess:
    """Stays open like a real chat process.

    Each message written to stdin gets the next of ``replies``; :meth:`emit`
    prints lines by itself (an agent finishing); an interrupt gets Claude
    Code's interrupted ``result`` unless the process is ``deaf``.
    """

    def __init__(self, replies: list[list[bytes]], *, deaf: bool = False) -> None:
        self.pid = 4343
        self._replies = list(replies)
        self._lines: queue.Queue[bytes | None] = queue.Queue()
        self.written: list[dict[str, Any]] = []
        self.deaf = deaf
        self.killed = self.closed = self.exited = False
        self.stdin = self
        self.stderr = iter([])
        self.stdout = self._out()

    # what the manager writes
    def write(self, data: bytes) -> None:
        if self.closed or self.exited:
            raise BrokenPipeError("closed")
        for raw in data.splitlines():
            obj = json.loads(raw)
            self.written.append(obj)
            if obj["type"] == "user":
                self.emit(*(self._replies.pop(0) if self._replies else [result()]))
            elif obj["type"] == "control_request" and not self.deaf:
                self.emit(line({"type": "control_response", "response": {"subtype": "success",
                                                                        "request_id": obj["request_id"]}}),
                          result(subtype="error_during_execution", is_error=True))

    def flush(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True
        self._lines.put(None)

    # what the test does
    def emit(self, *lines: bytes) -> None:
        for item in lines:
            self._lines.put(item)

    def messages(self) -> list[str]:
        return [w["message"]["content"] for w in self.written if w["type"] == "user"]

    # what the reader sees
    def _out(self):
        while True:
            try:
                item = self._lines.get(timeout=10)
            except queue.Empty:
                item = None
            if item is None:
                self.exited = True
                return
            yield item

    def kill(self) -> None:
        self.killed = True
        self._lines.put(None)

    def poll(self) -> int | None:
        return 0 if self.exited else None

    def wait(self) -> int:
        return 0


def page_kinds(h: Harness) -> list[str]:
    """What the page was told, leaving out the agent panel's own events."""
    return [k for k in h.kinds() if k != "agent"]


def test_the_next_message_goes_into_the_same_open_process(tmp_path: Path) -> None:
    live = LiveProcess([[init_line(), delta("a"), result()], [init_line(), delta("b"), result()]])
    h = Harness(tmp_path, [live])
    chat_id = h.send(None, "one")["chat"]["id"]
    h.send(chat_id, "two")
    assert len(h.spawned) == 1 and live.messages() == ["one", "two"]
    assert page_kinds(h) == ["text", "done"] and first(h, "text")["text"] == "b"
    assert not live.closed and not live.killed


def test_an_agent_that_finishes_after_the_reply_gets_a_reply_of_its_own(tmp_path: Path) -> None:
    live = LiveProcess([[
        init_line(), assistant([{"type": "tool_use", "id": "t1", "name": "Agent", "input": {"description": "Check"}}]),
        task_line("task_started", "a1", tool_use_id="t1", description="Check", is_backgrounded=True),
        line({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1",
                                                       "content": "Async agent launched"}]}}),
        delta("Started it."), result(),
    ]])
    h = Harness(tmp_path, [live])
    chat_id = h.send(None, "check in the background")["chat"]["id"]
    row = h.manager.chats()[0]
    assert row["running"] is False and row["agents"] == 1  # the reply ended, the agent did not
    h._done.clear()
    h.events.clear()
    live.emit(task_line("task_progress", "a1", description="Reading a.md"))
    live.emit(task_line("task_notification", "a1", status="completed", summary="done"), init_line())
    assert eventually(lambda: h.manager.chats()[0]["running"])  # Claude is replying by itself
    live.emit(delta("The agent found it."), result())
    h.wait()
    assert page_kinds(h) == ["turn_start", "text", "done"]
    assert {"chat": chat_id, "kind": "turn_start", "auto": True} in h.events
    assert h.manager.chats()[0]["agents"] == 0 and len(h.spawned) == 1


def test_stop_interrupts_the_reply_and_keeps_the_process(tmp_path: Path) -> None:
    live = LiveProcess([[init_line(), message_start(), delta("long")], [init_line(), delta("ok"), result()]])
    h = Harness(tmp_path, [live])
    chat_id = h.send(None, "write a lot", wait=False)["chat"]["id"]
    first(h, "text")
    h.manager.stop(chat_id)
    h.wait()
    done = h.events[-1]
    assert done["kind"] == "done" and done["interrupted"] is True and done["ok"] is True
    assert "stopped" not in done  # the agent panel keeps its agents running
    assert live.written[-1]["type"] == "control_request"
    assert live.written[-1]["request"] == {"subtype": "interrupt"}
    assert not live.killed
    h.send(chat_id, "next")
    assert len(h.spawned) == 1 and live.messages() == ["write a lot", "next"]


def test_stop_ends_a_process_that_does_not_stop(tmp_path: Path) -> None:
    live = LiveProcess([[init_line(), delta("x")]], deaf=True)
    h = Harness(tmp_path, [live])
    chat_id = h.send(None, "go", wait=False)["chat"]["id"]
    first(h, "text")
    h.manager.stop(chat_id)
    h.wait()
    assert live.killed and h.events[-1].get("stopped") is True


def test_agents_still_running_when_the_process_ends_are_reported_gone(tmp_path: Path) -> None:
    live = LiveProcess([[init_line(), task_line("task_started", "a1"), task_line("task_started", "b2"),
                         task_line("task_updated", "b2", patch={"status": "completed"}), result()]])
    h = Harness(tmp_path, [live])
    chat_id = h.send(None, "go")["chat"]["id"]
    assert h.manager.chats()[0]["agents"] == 1
    h.events.clear()
    h.manager.end(chat_id)
    assert eventually(lambda: {"chat": chat_id, "kind": "agents_gone"} in h.events)
    assert live.killed and "done" not in h.kinds()  # no reply was running
    assert eventually(lambda: h.manager.chats()[0]["agents"] == 0)


def test_a_new_model_needs_a_new_process_but_not_while_an_agent_works(tmp_path: Path) -> None:
    first_live = LiveProcess([[init_line(), result()], [init_line(), result()]])
    second_live = LiveProcess([[init_line(), result()]])
    h = Harness(tmp_path, [first_live, second_live])
    chat_id = h.send(None, "one")["chat"]["id"]
    first_live.emit(task_line("task_started", "a1"))
    assert eventually(lambda: h.manager.chats()[0]["agents"] == 1)
    h.manager.set_choice("haiku", "low")
    h.send(chat_id, "two")  # an agent is working: it stays in the old process
    assert len(h.spawned) == 1 and not first_live.closed
    first_live.emit(task_line("task_notification", "a1", status="completed"))
    assert eventually(lambda: h.manager.chats()[0]["agents"] == 0)
    h.send(chat_id, "three")
    assert len(h.spawned) == 2 and first_live.closed
    argv = h.spawned[1][0]
    assert argv[argv.index("--model") + 1] == "haiku" and argv[argv.index("--resume") + 1] == SESSION
    assert second_live.messages() == ["three"]


def test_an_idle_process_closes_itself_but_not_while_an_agent_works(tmp_path: Path) -> None:
    live = LiveProcess([[init_line(), task_line("task_started", "a1"), result()]])
    h = Harness(tmp_path, [live, LiveProcess([[init_line(), result()]])], live_idle=0.2)
    chat_id = h.send(None, "go")["chat"]["id"]
    time.sleep(0.6)
    assert not live.closed  # its agent is still working
    live.emit(task_line("task_notification", "a1", status="completed"))
    assert eventually(lambda: live.closed)
    h.send(chat_id, "later")  # the next message starts a new process on the same session
    assert len(h.spawned) == 2 and "--resume" in h.spawned[1][0]


def test_an_agents_question_still_pops_up_after_the_reply_ends(tmp_path: Path) -> None:
    live = LiveProcess([[init_line(), task_line("task_started", "a1", is_backgrounded=True), result()]])
    h = Harness(tmp_path, [live])
    chat_id = h.send(None, "go")["chat"]["id"]
    thread, box = tool_asks(h.permit_root / chat_id, WRITE_REQ)
    ev = first(h, "permission")
    h.manager.answer_permission(chat_id, ev["id"], "once")
    thread.join(3)
    assert box["answer"][0] is True


def test_the_longest_idle_process_closes_to_make_room(tmp_path: Path) -> None:
    lives = [LiveProcess([[init_line(), result()]]) for _ in range(3)]
    h = Harness(tmp_path, lives, max_live=2)
    h.send(None, "a")
    time.sleep(0.05)
    h.send(None, "b")
    assert not lives[0].closed
    h.send(None, "c")
    assert lives[0].closed and not lives[1].closed and not lives[2].closed


# ----------------------------------------------------------------------
# Compaction: Claude Code shrinks a long conversation into a summary
# ----------------------------------------------------------------------
# The live lines below are what Claude Code 2.1.317 printed for a real /compact
# in -p --output-format stream-json (2026-12-04), trimmed to the fields used.
def test_compaction_shows_a_status_and_a_divider() -> None:
    tr = Translator()
    assert tr.feed({"type": "system", "subtype": "status", "status": "compacting", "session_id": SESSION}) == [
        {"kind": "status", "status": "compacting"}]
    assert tr.feed({"type": "system", "subtype": "status", "status": None, "session_id": SESSION}) == [
        {"kind": "status", "status": ""}]
    (event,) = tr.feed({"type": "system", "subtype": "compact_boundary", "session_id": SESSION,
                        "compact_metadata": {"trigger": "manual", "pre_tokens": 33817, "post_tokens": 11823}})
    assert event == {"kind": "compacted", "trigger": "manual", "before": 33817, "after": 11823}
    # The summary comes as a "user" line with plain-string content: nothing is drawn for it.
    assert tr.feed({"type": "user", "session_id": SESSION, "message": {
        "role": "user", "content": "This session is being continued from a previous conversation that ran out"}}) == []
    # An agent compacting its own context is not the chat's business.
    assert tr.feed({"type": "system", "subtype": "status", "status": "compacting", "parent_tool_use_id": "t1"}) == []


def test_auto_compaction_and_odd_metadata() -> None:
    tr = Translator()
    (event,) = tr.feed({"type": "system", "subtype": "compact_boundary", "compact_metadata": {"trigger": "auto"}})
    assert event == {"kind": "compacted", "trigger": "auto"}
    (event,) = tr.feed({"type": "system", "subtype": "compact_boundary", "compact_metadata": "junk"})
    assert event == {"kind": "compacted", "trigger": "manual"}
    (event,) = tr.feed({"type": "system", "subtype": "compact_boundary",
                        "compact_metadata": {"trigger": "auto", "pre_tokens": -5, "post_tokens": "12"}})
    assert event == {"kind": "compacted", "trigger": "auto"}


def test_reopened_chat_hides_the_compaction_summary(tmp_path: Path) -> None:
    home, cwd = tmp_path / "home", Path("C:/Users/Me/Desktop/VaultNotes")
    path = history_path(SESSION, cwd, home)
    path.parent.mkdir(parents=True)
    summary = "This session is being continued from a previous conversation that ran out of context. ..."
    rows = [
        {"type": "user", "message": {"role": "user", "content": "First question"}},
        {"type": "assistant", "message": {"id": "m", "content": [{"type": "text", "text": "First answer"}]}},
        # Saved form of an auto compaction (camelCase metadata), then its flagged summary.
        {"type": "system", "subtype": "compact_boundary", "content": "Conversation compacted",
         "compactMetadata": {"trigger": "auto", "preTokens": 214589, "postTokens": 16547}},
        {"type": "user", "isCompactSummary": True, "message": {"role": "user", "content": summary}},
        {"type": "user", "message": {"role": "user", "content": "Next question"}},
        # A manual one whose summary is not flagged: recognised by its wording right after the boundary.
        {"type": "system", "subtype": "compact_boundary", "compactMetadata": {"trigger": "manual"}},
        {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": summary}]}},
        {"type": "user", "message": {"role": "user", "content": "<local-command-stdout>Compacted </local-command-stdout>"}},
        # The same words typed later, not right after a boundary, are the user's own.
        {"type": "user", "message": {"role": "user", "content": summary}},
    ]
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    events = read_history(SESSION, cwd, home)
    assert [e["kind"] for e in events] == ["user", "text", "compacted", "user", "compacted", "user"]
    assert events[2] == {"kind": "compacted", "trigger": "auto", "before": 214589, "after": 16547}
    assert events[3]["text"] == "Next question"
    assert events[4] == {"kind": "compacted", "trigger": "manual"}
    assert events[5]["text"].startswith("This session is being continued")


def test_live_compaction_reaches_the_page(tmp_path: Path) -> None:
    h = Harness(tmp_path, [reply(
        line({"type": "system", "subtype": "status", "status": "compacting", "session_id": SESSION}),
        line({"type": "system", "subtype": "status", "status": None, "session_id": SESSION}),
        line({"type": "system", "subtype": "compact_boundary", "session_id": SESSION,
              "compact_metadata": {"trigger": "manual", "pre_tokens": 2000, "post_tokens": 1000}}),
        result(result=""),
    )])
    h.send(None, "/compact")
    kinds = [e["kind"] for e in h.events]
    assert kinds.index("status") < kinds.index("compacted") < kinds.index("done")
    assert {"kind": "compacted", "trigger": "manual", "before": 2000, "after": 1000}.items() <= next(
        e for e in h.events if e["kind"] == "compacted").items()


# ----------------------------------------------------------------------
# A PreToolUse hook that blocks a call is not a permission: no "Allow" card
# ----------------------------------------------------------------------
HOOK_TEXT = ("PreToolUse:mcp__plugin_slack_slack__slack_send_message hook error: "
             "[C:/x/python.exe C:/x/post_audit_gate.py]: POST BLOCKED: no passing audit for this exact text.")


def test_is_hook_block() -> None:
    assert is_hook_block(HOOK_TEXT)
    assert is_hook_block([{"type": "text", "text": "  " + HOOK_TEXT}])
    assert not is_hook_block("Permission to use Write has been denied.")
    assert not is_hook_block("PreToolUse: something else entirely")
    assert not is_hook_block(None)


def test_a_hook_block_gets_a_note_not_an_allow_card(tmp_path: Path) -> None:
    send = "mcp__plugin_slack_slack__slack_send_message"
    h = Harness(tmp_path, [reply(
        assistant([{"type": "tool_use", "id": "t1", "name": send, "input": {"channel_id": "C1", "message": "hi"}},
                   {"type": "tool_use", "id": "t2", "name": "Write", "input": {"file_path": "C:/n/a.md", "content": "c"}}]),
        line({"type": "user", "session_id": SESSION, "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "t1", "is_error": True, "content": HOOK_TEXT},
            {"type": "tool_result", "tool_use_id": "t2", "is_error": True,
             "content": "Claude requested permissions to write to C:/n/a.md, but you haven't granted it yet."}]}}),
        result(permission_denials=[
            {"tool_name": send, "tool_use_id": "t1", "tool_input": {"channel_id": "C1", "message": "hi"}},
            {"tool_name": "Write", "tool_use_id": "t2", "tool_input": {"file_path": "C:/n/a.md", "content": "c"}},
        ]),
    )])
    h.send(None, "post it")
    done = h.events[-1]
    assert done["kind"] == "done"
    assert [c["id"] for c in done["denials"]] == ["t2"]  # the real permission denial keeps its card
    assert done["hook_blocked"] == [send]

def test_an_inbox_chat_keeps_its_hidden_context_on_every_turn_and_across_a_restart(tmp_path: Path) -> None:
    h = Harness(tmp_path, [reply(delta("a"), result()), reply(delta("b"), result()), reply(delta("c"), result())])

    def prompt_at(i: int) -> str:
        argv = h.spawned[i][0]
        return argv[argv.index("--append-system-prompt") + 1]

    chat_id = h.manager.send(None, "From Tim in #support:\n> look at this", cwd=h.root, encrypted_dir=h.encrypted,
                             notes_root=h.root, context="Channel C1, ts 1.2. Post the reply in that thread.")["chat"]["id"]
    h.wait()
    assert prompt_at(0).startswith("You are running in the Claude space")  # the app's rules come first
    assert "<request_context>\nChannel C1, ts 1.2." in prompt_at(0)
    h.send(chat_id, "and now?")
    assert "Channel C1, ts 1.2." in prompt_at(1)  # later turns keep it
    h.send(None, "plain")
    assert "request_context" not in prompt_at(2)  # other chats don't get it
    saved = h.manager.dump()
    assert {c["id"]: c.get("context") for c in saved}[chat_id] == "Channel C1, ts 1.2. Post the reply in that thread."
    fresh = ClaudeManager(lambda *_: None)
    fresh.load(saved)
    assert fresh.dump() == saved  # survives a restart


def test_an_inbox_thread_is_found_again_and_a_follow_up_brings_its_own_context(tmp_path: Path) -> None:
    h = Harness(tmp_path, [reply(delta("a"), result()), reply(delta("b"), result()), reply(delta("c"), result())])

    def prompt_at(i: int) -> str:
        argv = h.spawned[i][0]
        return argv[argv.index("--append-system-prompt") + 1]

    assert h.manager.thread_chat("C1:1.0") is None
    chat_id = h.manager.send(None, "Juno · Tim\n\n> first", cwd=h.root, encrypted_dir=h.encrypted,
                             notes_root=h.root, context="From Tim, ts 1.0", thread="C1:1.0")["chat"]["id"]
    h.wait()
    assert h.manager.thread_chat("C1:1.0") == chat_id and h.manager.thread_chat("C1:9.9") is None
    h.manager.send(chat_id, "Juno · Ann\n\n> follow-up", cwd=h.root, encrypted_dir=h.encrypted,
                   notes_root=h.root, context="From Ann, ts 1.5", thread="C1:1.0")
    h.wait()
    assert "From Ann, ts 1.5" in prompt_at(1) and "From Tim" not in prompt_at(1)  # the follow-up's asker wins
    assert h.spawned[1][0][h.spawned[1][0].index("--resume") + 1] == h.manager._chat(chat_id).session_id
    h.send(chat_id, "typed by Juan")
    assert "From Ann, ts 1.5" in prompt_at(2)  # a turn typed here keeps the last context
    saved = h.manager.dump()
    assert {c["id"]: c.get("thread") for c in saved}[chat_id] == "C1:1.0"
    fresh = ClaudeManager(lambda *_: None)
    fresh.load(saved)
    assert fresh.thread_chat("C1:1.0") == chat_id  # found again after a restart


def test_too_long_a_thread_key_is_refused(tmp_path: Path) -> None:
    h = Harness(tmp_path, [])
    with pytest.raises(ClaudeError) as exc:
        h.manager.send(None, "hi", cwd=h.root, encrypted_dir=h.encrypted, notes_root=h.root, thread="x" * 121)
    assert exc.value.code == "invalid_input"


def test_too_much_context_is_refused(tmp_path: Path) -> None:
    h = Harness(tmp_path, [])
    with pytest.raises(ClaudeError) as exc:
        h.manager.send(None, "hi", cwd=h.root, encrypted_dir=h.encrypted, notes_root=h.root, context="x" * 20_001)
    assert exc.value.code == "invalid_input"


def test_clearing_a_project_removes_only_its_finished_chats() -> None:  # 2026-12-09
    import types
    manager = ClaudeManager(lambda *_: None)
    project = manager.save_project(None, "Support", "")
    other = manager.save_project(None, "Other", "")
    base = {"session": SESSION, "title": "t", "updated": "2026-01-01T00:00:00+00:00", "project": project["id"]}
    manager.load([
        {**base, "id": "a" * 32, "outcome": "posted"},
        {**base, "id": "b" * 32, "outcome": "replied", "unseen": True},
        {**base, "id": "c" * 32, "outcome": "replied"},
        {**base, "id": "d" * 32, "outcome": "failed"},       # needs a look: stays
        {**base, "id": "e" * 32, "outcome": "denied"},       # reloaded: its cards are gone, so it's a reply
        {**base, "id": "f" * 32},                            # replying: stays
        {**base, "id": "1" * 32, "project": other["id"]},   # another project: stays
        {**{k: v for k, v in base.items() if k != "project"}, "id": "2" * 32},  # no project: stays
    ])
    manager._chats["f" * 32].turn = types.SimpleNamespace(stop=lambda: None)
    assert manager.clear_project(project["id"]) == 4
    assert sorted(c["id"][0] for c in manager.chats()) == ["1", "2", "d", "f"]
    assert manager.clear_project(project["id"]) == 0
    with pytest.raises(ClaudeError):
        manager.clear_project("f" * 32)


def test_clearing_a_project_through_the_api_is_saved(tmp_path: Path) -> None:  # 2026-12-09
    api = make_api(tmp_path, FakeWindow())
    h = Harness(tmp_path, [reply(delta("ok"), result())])
    api.claude = ClaudeManager(h._emit, api._claude_chats_changed, spawn=h._spawn, find=lambda: "claude")
    api.claude_enable()
    project = api.claude_project_save(None, "Support", "")["project"]
    api.claude_send(None, "Hello", project["id"])
    h.wait()
    assert eventually(lambda: saved(tmp_path)["chats"])
    out = api.claude_project_clear(project["id"])
    assert out["ok"] and out["removed"] == 1 and out["chats"] == []
    assert out["projects"][0]["id"] == project["id"]  # the project itself stays
    assert eventually(lambda: saved(tmp_path)["chats"] == [])
