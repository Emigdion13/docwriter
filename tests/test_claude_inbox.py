"""The Claude space's inbox: requests other tools drop in become new chats."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from vaultnotes.api import Api
from vaultnotes.backup.gdrive_auth import TokenStore
from vaultnotes.claude_chat import ClaudeError, _Chat
from vaultnotes.claude_inbox import InboxBusy, InboxReject, InboxRetry, InboxWatcher, pending, read_request
from vaultnotes.config import Config


def drop(folder: Path, name: str, data: Any) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return path


# -- the watcher --------------------------------------------------------
def test_requests_are_delivered_oldest_first_and_removed(tmp_path: Path) -> None:
    drop(tmp_path, "2.json", {"project": "Support", "text": "second"})
    drop(tmp_path, "1.json", {"project": "Support", "text": "first"})
    got: list[tuple[str, str]] = []
    assert InboxWatcher(tmp_path, lambda p, t, c, h: got.append((p, t))).poll_once() == 2
    assert got == [("Support", "first"), ("Support", "second")]
    assert pending(tmp_path) == []


@pytest.mark.parametrize("data", [
    "not json", "[]", {"text": "no project"}, {"project": "Support"},
    {"project": "Support", "text": "   "}, {"project": "x" * 81, "text": "hi"}, {"project": 3, "text": "hi"},
])
def test_damaged_requests_move_to_bad(tmp_path: Path, data: Any) -> None:
    drop(tmp_path, "1.json", data)
    got: list[Any] = []
    assert InboxWatcher(tmp_path, lambda p, t, c, h: got.append(p)).poll_once() == 0
    assert got == []
    assert (tmp_path / "bad" / "1.json").is_file()
    assert pending(tmp_path) == []


def test_a_request_that_must_wait_stays_and_holds_the_rest(tmp_path: Path) -> None:
    drop(tmp_path, "1.json", {"project": "Support", "text": "first"})
    drop(tmp_path, "2.json", {"project": "Support", "text": "second"})
    calls: list[str] = []

    def busy(project: str, text: str, context: str, thread: str) -> None:
        calls.append(text)
        raise InboxRetry

    assert InboxWatcher(tmp_path, busy).poll_once() == 0
    assert calls == ["first"]
    assert [p.name for p in pending(tmp_path)] == ["1.json", "2.json"]


def test_a_refused_request_moves_to_bad_and_the_next_one_runs(tmp_path: Path) -> None:
    drop(tmp_path, "1.json", {"project": "Support", "text": "refused"})
    drop(tmp_path, "2.json", {"project": "Support", "text": "fine"})
    got: list[str] = []

    def deliver(project: str, text: str, context: str, thread: str) -> None:
        if text == "refused":
            raise InboxReject
        got.append(text)

    assert InboxWatcher(tmp_path, deliver).poll_once() == 1
    assert got == ["fine"]
    assert (tmp_path / "bad" / "1.json").is_file()


def test_a_busy_thread_waits_alone_and_keeps_its_order(tmp_path: Path) -> None:
    drop(tmp_path, "1.json", {"project": "Support", "text": "follow-up A", "thread": "C1:1.0"})
    drop(tmp_path, "2.json", {"project": "Support", "text": "new B", "thread": "C1:2.0"})
    drop(tmp_path, "3.json", {"project": "Support", "text": "second follow-up A", "thread": "C1:1.0"})
    calls: list[str] = []

    def deliver(project: str, text: str, context: str, thread: str) -> None:
        calls.append(text)
        if thread == "C1:1.0":
            raise InboxBusy

    assert InboxWatcher(tmp_path, deliver).poll_once() == 1
    assert calls == ["follow-up A", "new B"]  # B went ahead; A's second message never jumped the first
    assert [p.name for p in pending(tmp_path)] == ["1.json", "3.json"]


@pytest.mark.parametrize("thread", [5, "x" * 121])
def test_a_bad_thread_key_is_damaged(tmp_path: Path, thread: Any) -> None:
    assert read_request(drop(tmp_path, "1.json", {"project": "Support", "text": "hi", "thread": thread})) is None


def test_an_oversized_file_is_damaged(tmp_path: Path) -> None:
    path = drop(tmp_path, "1.json", {"project": "Support", "text": "x" * 210_000})
    assert read_request(path) is None


def test_a_missing_folder_is_just_empty(tmp_path: Path) -> None:
    assert InboxWatcher(tmp_path / "nope", lambda p, t, c, h: None).poll_once() == 0


# -- the Api ------------------------------------------------------------
@pytest.fixture
def api(tmp_path: Path) -> Api:
    cfg = Config(settings_path=tmp_path / "settings.json")
    cfg.data["notes_root"] = str(tmp_path / "notes")
    cfg.save()
    cfg.ensure_folders()
    return Api(config=cfg, app_dir=tmp_path / "appdata", drive_store=TokenStore(memory=True))


class Sent:
    def __init__(self, api: Api, monkeypatch: pytest.MonkeyPatch, error: str | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.events: list[tuple[str, dict[str, Any]]] = []

        def send(chat_id: Any, text: Any, **kw: Any) -> dict[str, Any]:
            if error:
                raise ClaudeError(error, "no")
            self.calls.append({"chat_id": chat_id, "text": text, **kw})
            return {"chat": {"id": "c" * 32, "title": text.splitlines()[0]}}

        monkeypatch.setattr(api.claude, "send", send)
        monkeypatch.setattr(api, "_emit", lambda name, data: self.events.append((name, data)))


def test_the_watcher_is_not_started_by_the_api(api: Api) -> None:
    assert api.claude_inbox._thread is None


def test_nothing_starts_while_the_claude_space_is_off(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    sent = Sent(api, monkeypatch)
    with pytest.raises(InboxRetry):
        api._claude_inbox_deliver("Support", "hello")
    assert sent.calls == []


def test_a_request_starts_a_chat_in_the_named_project(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    api._save_claude(enabled=True)
    support = api.claude.save_project(None, "Support", "be brief")
    sent = Sent(api, monkeypatch)
    api._claude_inbox_deliver("support", "Juno · Tim: look at this\nmore")
    assert len(sent.calls) == 1
    call = sent.calls[0]
    assert call["chat_id"] is None and call["project_id"] == support["id"]
    assert call["text"].startswith("Juno · Tim")
    # The text goes along: the page draws it as the chat's first message.
    assert sent.events == [("claude_event", {"chat": "c" * 32, "kind": "inbox",
                                             "text": "Juno · Tim: look at this\nmore",
                                             "title": "Juno · Tim: look at this", "project": "Support",
                                             "project_id": support["id"], "followup": False})]
    assert len(api.claude.projects()) == 1  # matched, not duplicated


def test_a_missing_project_is_made(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    api._save_claude(enabled=True)
    sent = Sent(api, monkeypatch)
    api._claude_inbox_deliver("Support", "hello")
    [project] = api.claude.projects()
    assert project["name"] == "Support"
    assert sent.calls[0]["project_id"] == project["id"]


@pytest.mark.parametrize("code, outcome", [("too_many", InboxRetry), ("no_claude", InboxRetry),
                                           ("invalid_input", InboxReject), ("not_found", InboxReject)])
def test_send_errors_wait_or_refuse(api: Api, monkeypatch: pytest.MonkeyPatch, code: str, outcome: type) -> None:
    api._save_claude(enabled=True)
    Sent(api, monkeypatch, error=code)
    with pytest.raises(outcome):
        api._claude_inbox_deliver("Support", "hello")


def test_a_follow_up_in_the_same_thread_continues_its_chat(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    api._save_claude(enabled=True)
    support = api.claude.save_project(None, "Support", "")
    old = _Chat("a" * 32, "Juno · Tim", session_id="s", project=support["id"], thread="C1:1.0")
    api.claude._chats[old.id] = old
    sent = Sent(api, monkeypatch)
    api._claude_inbox_deliver("Support", "Juno · Ann\n\n> and this?", "From Ann", "C1:1.0")
    api._claude_inbox_deliver("Support", "Juno · Bo\n\n> new thing", "From Bo", "C1:2.0")
    follow, new = sent.calls
    assert follow["chat_id"] == old.id and follow["project_id"] is None and follow["context"] == "From Ann"
    assert new["chat_id"] is None and new["project_id"] == support["id"] and new["thread"] == "C1:2.0"
    assert [e[1]["followup"] for e in sent.events] == [True, False]


@pytest.mark.parametrize("code", ["busy", "not_found"])
def test_a_follow_up_waits_while_its_chat_is_busy(api: Api, monkeypatch: pytest.MonkeyPatch, code: str) -> None:
    api._save_claude(enabled=True)
    api.claude._chats["a" * 32] = _Chat("a" * 32, "Juno · Tim", session_id="s", thread="C1:1.0")
    Sent(api, monkeypatch, error=code)
    with pytest.raises(InboxBusy):
        api._claude_inbox_deliver("Support", "more", "", "C1:1.0")


def test_context_is_read_and_must_be_text(tmp_path: Path) -> None:
    ok = drop(tmp_path, "1.json", {"project": "Support", "text": "hi", "context": "  rules  "})
    assert read_request(ok) == ("Support", "hi", "rules", "")
    plain = drop(tmp_path, "2.json", {"project": "Support", "text": "hi"})
    assert read_request(plain) == ("Support", "hi", "", "")
    bad = drop(tmp_path, "3.json", {"project": "Support", "text": "hi", "context": 5})
    assert read_request(bad) is None


def test_the_context_goes_to_send_not_to_the_window(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    api._save_claude(enabled=True)
    sent = Sent(api, monkeypatch)
    api._claude_inbox_deliver("Support", "From Tim:\n> hi", "ids and rules")
    assert sent.calls[0]["context"] == "ids and rules"
    assert sent.events[0][1]["text"] == "From Tim:\n> hi"


def test_the_history_space_reads_finished_replies_through_the_bridge(api: Api) -> None:
    api.claude.run_log.add({"chat": "c" * 32, "status": "posted", "cost": 1.5, "cost_exact": True,
                            "origin": {"via": "slack", "who": "Ana", "where": "#support"}})
    res = api.claude_runs()
    assert res["ok"] and res["runs"][0]["status"] == "posted" and res["runs"][0]["who"] == "Ana"
    assert res["runs"][0]["title"] is None  # no such chat in the list
