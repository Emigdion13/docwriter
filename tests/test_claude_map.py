"""The Map space's live picture of a reply (vaultnotes.claude_map + ClaudeManager hooks)."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

import pytest

from vaultnotes.claude_chat import ClaudeManager
from vaultnotes.claude_map import DEFAULT_RATE, DEFAULT_WINDOW, Book, LiveRun, origin_of, weighted

from tests.test_claude_chat import FakeProcess


def line(obj: dict[str, Any]) -> bytes:
    return (json.dumps(obj) + "\n").encode()


SESSION = "0d6f4c2e-1b2a-4c3d-9e8f-123456789abc"
INIT = {"type": "system", "subtype": "init", "model": "claude-opus-5-5", "session_id": SESSION}


def main_msg(mid: str, usage: dict[str, Any], *blocks: dict[str, Any]) -> dict[str, Any]:
    return {"type": "assistant", "session_id": SESSION, "parent_tool_use_id": None,
            "message": {"id": mid, "model": "claude-opus-5-5", "usage": usage, "content": list(blocks)}}


def sub_msg(mid: str, parent: str, *blocks: dict[str, Any]) -> dict[str, Any]:
    return {"type": "assistant", "session_id": SESSION, "parent_tool_use_id": parent,
            "message": {"id": mid, "model": "claude-haiku-5-5", "content": list(blocks),
                        "usage": {"input_tokens": 100, "output_tokens": 10}}}


def tool(tid: str, name: str, **tool_input: Any) -> dict[str, Any]:
    return {"type": "tool_use", "id": tid, "name": name, "input": tool_input}


def result_for(*tids: str, error: bool = False) -> dict[str, Any]:
    return {"type": "user", "session_id": SESSION, "parent_tool_use_id": None,
            "message": {"content": [{"type": "tool_result", "tool_use_id": t, "is_error": error, "content": "x"}
                                    for t in tids]}}


USAGE = {"input_tokens": 10, "cache_read_input_tokens": 40_000, "cache_creation_input_tokens": 2_000,
         "output_tokens": 300}
RESULT = {"type": "result", "subtype": "success", "session_id": SESSION, "total_cost_usd": 0.5,
          "duration_ms": 9000,
          "modelUsage": {"claude-opus-5-5": {"inputTokens": 10_000, "outputTokens": 2_000,
                                             "cacheReadInputTokens": 0, "cacheCreationInputTokens": 0,
                                             "costUSD": 0.5, "contextWindow": 1_000_000}}}

SLACK_TEXT = ("Juno · Ana Ruiz in #support: why did PA 12 fail\n\nSlack request for Juno...\n\n"
              "From: Ana Ruiz (U07ABC123)\nChannel: #support (C01XYZ789)\nTime: 2026-12-05 10:00\n")


class Clock:
    def __init__(self) -> None:
        self.t = 1_000.0

    def __call__(self) -> float:
        return self.t


# -- origin and weights --------------------------------------------------
def test_origin_reads_juno_watch_requests() -> None:
    assert origin_of(SLACK_TEXT) == {"who": "Ana Ruiz", "where": "#support", "via": "slack"}


def test_origin_of_a_typed_message_is_the_app() -> None:
    assert origin_of("From: me, a typed line")["via"] == "app"
    assert origin_of(None) == {"who": "You", "where": "VaultNotes chat", "via": "app"}


def test_weighted_matches_the_measured_sonnet_reply() -> None:
    """The 2026-12-05 probe: 2 in, 33 963 cache writes (5 min), 4 out cost $0.0849515."""
    usage = {"input_tokens": 2, "cache_creation_input_tokens": 33_963, "cache_read_input_tokens": 0,
             "cache_creation": {"ephemeral_5m_input_tokens": 33_963, "ephemeral_1h_input_tokens": 0},
             "output_tokens": 4}
    assert weighted(usage) * DEFAULT_RATE == pytest.approx(0.0849515, rel=1e-6)


def test_one_hour_cache_writes_cost_more() -> None:
    five = {"cache_creation_input_tokens": 1000}
    hour = {"cache_creation_input_tokens": 1000, "cache_creation": {"ephemeral_1h_input_tokens": 1000}}
    assert weighted(hour) > weighted(five)


# -- a whole run -----------------------------------------------------------
def run_stream(run: LiveRun, clock: Clock) -> None:
    run.feed(INIT)
    run.feed(main_msg("m1", USAGE, tool("a1", "Agent", description="Trace the bug", subagent_type="code-tracer"),
                      tool("g1", "Grep", pattern="needle")))
    clock.t += 2
    run.feed(sub_msg("s1", "a1", tool("s1t", "Read", file_path="C:/x/y.py")))
    run.feed(sub_msg("s1", "a1"))  # the same message again: counted once


def test_live_run_tracks_agents_tools_context_and_estimate() -> None:
    clock, book = Clock(), Book()
    run = LiveRun("c1", "Why did PA 12 fail", "Support", SLACK_TEXT, book, clock=clock)
    run_stream(run, clock)
    snap = run.snapshot("working")

    assert snap["origin"]["who"] == "Ana Ruiz" and snap["project"] == "Support"
    assert snap["model"] == "claude-opus-5-5"
    assert snap["context"] == {"used": 42_010, "window": DEFAULT_WINDOW}
    assert snap["tool"]["name"] == "Grep"
    [agent] = snap["agents"]
    assert agent["kind"] == "code-tracer" and agent["label"] == "Trace the bug"
    assert agent["tool"]["name"] == "Read" and agent["steps"] == 1 and not agent["done"]
    assert snap["trail"] == ["Agent", "Grep", "Read"] and snap["tools"] == 3
    assert snap["elapsed_ms"] == 2000 and not snap["cost_exact"]
    expected = (weighted(USAGE) + weighted({"input_tokens": 100, "output_tokens": 10})) * DEFAULT_RATE
    assert snap["cost"] == pytest.approx(expected, abs=1e-4)
    assert snap["tokens"]["input"] == 110 and snap["tokens"]["cache_read"] == 40_000

    run.feed(result_for("a1", "g1"))
    snap = run.snapshot()
    assert snap["agents"][0]["done"] and snap["tool"] is None


def test_finish_uses_the_exact_cost_learns_the_rate_and_counts_today() -> None:
    clock, book = Clock(), Book()
    run = LiveRun("c1", "t", None, "hi", book, clock=clock)
    run_stream(run, clock)
    run.feed(RESULT)
    clock.t += 1
    run.finish("posted")
    snap = run.snapshot("working")

    assert snap["status"] == "posted" and snap["cost"] == 0.5 and snap["cost_exact"]
    assert snap["elapsed_ms"] == 3000 and snap["agents"][0]["done"]
    assert book.rate("claude-opus-5-5") == pytest.approx(0.5 / (10_000 + 2_000 * 5))
    assert book.window("claude-opus-5-5") == 1_000_000
    assert book.today()["runs"] == 1 and book.today()["cost"] == 0.5 and book.today()["ms"] == 3000
    run.finish("failed")  # a second finish changes nothing
    assert book.today()["runs"] == 1 and run.snapshot()["status"] == "posted"


def test_tiny_replies_do_not_teach_a_rate() -> None:
    book = Book()
    book.learn({"m": {"inputTokens": 5, "outputTokens": 1, "costUSD": 0.0001}})
    assert book.rate("m") == DEFAULT_RATE


def test_book_persists_numbers_only_and_resets_on_a_new_day(tmp_path: Path) -> None:
    path = tmp_path / "claude-map.json"
    day = ["2026-12-05"]
    book = Book(path, today=lambda: day[0])
    book.learn(RESULT["modelUsage"])
    book.add_run(0.5, 9000)
    again = Book(path, today=lambda: day[0])
    assert again.today()["runs"] == 1 and again.window("claude-opus-5-5") == 1_000_000
    assert set(json.loads(path.read_text())) == {"rates", "windows", "day"}
    day[0] = "2026-12-06"
    assert Book(path, today=lambda: day[0]).today()["runs"] == 0
    assert again.today()["runs"] == 0


def test_damaged_book_file_is_ignored(tmp_path: Path) -> None:
    path = tmp_path / "claude-map.json"
    path.write_text("{not json")
    assert Book(path).rate("x") == DEFAULT_RATE


# -- background agents and costs that add up over a process ------------------
def task(subtype: str, task_id: str, **fields: Any) -> dict[str, Any]:
    return {"type": "system", "subtype": subtype, "task_id": task_id, "session_id": SESSION, **fields}


def test_a_background_agent_runs_until_its_task_ends_not_its_tool_result() -> None:
    run = LiveRun("c1", "t", None, "hi", Book())
    run.feed(main_msg("m1", USAGE, tool("a1", "Agent", description="Check", subagent_type="log-analyst")))
    run.feed(task("task_started", "k1", tool_use_id="a1", description="Check", is_backgrounded=True))
    run.feed(result_for("a1"))  # "Async agent launched"
    assert run.running_agents() == 1
    run.feed(task("task_progress", "k1", description="Querying   App Insights", usage={"tool_uses": 4}))
    [agent] = run.snapshot()["agents"]
    assert agent["now"] == "Querying App Insights" and agent["steps"] == 4 and not agent["done"]
    run.feed(task("task_notification", "k1", status="completed"))
    assert run.running_agents() == 0 and run.snapshot()["agents"][0]["ok"]


def test_a_background_command_is_a_crew_member_too() -> None:
    run = LiveRun("c1", "t", None, "hi", Book())
    run.feed(task("task_started", "b1", description="npm test", task_type="local_bash"))
    run.feed(task("task_updated", "b1", patch={"status": "failed"}))
    [agent] = run.snapshot()["agents"]
    assert agent["kind"] == "command" and agent["done"] and not agent["ok"]
    assert not run.feed(task("task_progress", "unknown"))


def test_cost_is_measured_from_the_process_total_at_the_start() -> None:
    """total_cost_usd adds up over one process's replies; a later reply counts only its part."""
    run = LiveRun("c1", "t", None, "hi", Book(), cost_base=0.079)
    run.feed(main_msg("m1", USAGE))
    run.feed({**RESULT, "total_cost_usd": 0.169})
    assert run.snapshot()["cost"] == pytest.approx(0.09) and run.snapshot()["cost_exact"]
    run.feed(main_msg("m2", {"input_tokens": 1000}))  # Claude goes on after an agent finished
    snap = run.snapshot()
    learned = run.book.rate("claude-opus-5-5")  # taught by RESULT's modelUsage
    assert snap["cost"] == pytest.approx(0.09 + 1000 * learned, abs=1e-4) and not snap["cost_exact"]


# -- through the manager ---------------------------------------------------
def test_manager_pulses_the_map_and_keeps_recent(tmp_path: Path) -> None:
    pulses: list[dict[str, Any]] = []
    done = threading.Event()

    def on_map(snapshot: dict[str, Any]) -> None:
        pulses.append(snapshot)
        if snapshot["status"] not in ("working", "ask"):
            done.set()

    lines = [line(INIT),
             line(main_msg("m1", USAGE, tool("a1", "Agent", description="Look", subagent_type="Explore"))),
             line(sub_msg("s1", "a1", tool("s1t", "Grep", pattern="x"))),
             line(result_for("a1")), line(RESULT)]
    root = tmp_path / "notes"
    root.mkdir()
    manager = ClaudeManager(lambda *_: None, spawn=lambda *a: FakeProcess(lines), find=lambda: "claude",
                            kill=lambda p: p.kill(), queue_root=tmp_path / "q", permit_root=tmp_path / "p",
                            on_map=on_map)
    manager.send(None, SLACK_TEXT, cwd=root, encrypted_dir=root / "vaults" / "encrypted", notes_root=root)
    assert done.wait(5), "the Map never heard the end"

    assert pulses[0]["status"] == "working" and pulses[0]["origin"]["via"] == "slack"
    last = pulses[-1]
    assert last["status"] == "replied" and last["cost"] == 0.5 and last["agents"][0]["done"]
    state = manager.map_state()
    assert [r["chat"] for r in state["runs"]] == [last["chat"]]
    assert state["recent"][0]["title"] == last["title"] and state["today"]["runs"] == 1


# -- the open-process engine (feature/vaultnotes-next) ----------------------
def _harness_with_map(tmp_path: Path, live: Any) -> tuple[Any, list[dict[str, Any]]]:
    from tests.test_claude_chat import Harness
    pulses: list[dict[str, Any]] = []
    return Harness(tmp_path, [live], on_map=pulses.append), pulses


def test_each_message_into_an_open_process_is_its_own_run(tmp_path: Path) -> None:
    from tests.test_claude_chat import LiveProcess, delta, init_line, result
    live = LiveProcess([[init_line(), delta("a"), result()], [init_line(), delta("b"), result()]])
    h, pulses = _harness_with_map(tmp_path, live)
    chat_id = h.send(None, SLACK_TEXT)["chat"]["id"]
    h.send(chat_id, "and one more thing")
    assert len(h.spawned) == 1
    starts = [p for p in pulses if p["status"] == "working"]
    assert {p["started"] for p in starts} and starts[0]["origin"]["via"] == "slack"
    assert starts[-1]["origin"]["via"] == "app"  # the follow-up was typed by Juan
    state = h.manager.map_state()
    assert len(state["recent"]) == 2 and state["today"]["runs"] == 2
    assert [r["status"] for r in state["runs"]] == [state["recent"][0]["status"]]


def test_a_reply_claude_starts_by_itself_keeps_the_asker(tmp_path: Path) -> None:
    from tests.test_claude_chat import LiveProcess, delta, eventually, init_line, result
    live = LiveProcess([[init_line(), delta("Started it."), result()]])
    h, pulses = _harness_with_map(tmp_path, live)
    h.send(None, SLACK_TEXT)
    h._done.clear()
    live.emit(init_line(), delta("The agent found it."), result())
    h.wait()
    assert eventually(lambda: h.manager.map_state()["today"]["runs"] == 2)
    assert h.manager.map_state()["recent"][0]["origin"]["who"] == "Ana Ruiz"


def test_a_job_with_a_background_agent_stays_on_the_map_until_the_agent_ends(tmp_path: Path) -> None:
    """Juan's 2026-12-05 report: a Juno chat was working (its agent) but the Map showed nothing."""
    from tests.test_claude_chat import LiveProcess, assistant, delta, eventually, init_line, result, task_line
    agent_call = {"type": "tool_use", "id": "t1", "name": "Agent",
                  "input": {"description": "Nightly job runs", "subagent_type": "log-analyst"}}
    live = LiveProcess([[
        init_line(), assistant([agent_call]),
        task_line("task_started", "a1", tool_use_id="t1", description="Nightly job runs", is_backgrounded=True),
        line({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1",
                                                       "content": "Async agent launched"}]}}),
        delta("Started it."), result(total_cost_usd=0.30),
    ]])
    h, pulses = _harness_with_map(tmp_path, live)
    h.send(None, SLACK_TEXT)
    assert eventually(lambda: pulses and pulses[-1]["waiting"])
    [run] = h.manager.map_state()["runs"]
    assert run["status"] == "working" and run["waiting"] and run["cost"] == 0.30
    assert run["agents"][0]["kind"] == "log-analyst" and not run["agents"][0]["done"]

    live.emit(task_line("task_progress", "a1", description="Counting runs per night"))
    assert eventually(lambda: pulses[-1]["agents"][0].get("now") == "Counting runs per night")
    h._done.clear()
    live.emit(task_line("task_notification", "a1", status="completed"), init_line(),
              delta("The job ran every night."), result(total_cost_usd=0.45))
    h.wait()
    assert eventually(lambda: h.manager.map_state()["today"]["runs"] == 1)
    state = h.manager.map_state()
    [done] = state["recent"]  # one job, not one per reply
    assert done["origin"]["who"] == "Ana Ruiz" and done["cost"] == pytest.approx(0.45)
    assert state["runs"][0]["agents"][0]["done"] and not state["runs"][0]["waiting"]


def test_a_follow_up_in_the_same_process_counts_only_its_own_cost(tmp_path: Path) -> None:
    from tests.test_claude_chat import LiveProcess, delta, init_line, result
    live = LiveProcess([[init_line(), delta("a"), result(total_cost_usd=0.08)],
                        [init_line(), delta("b"), result(total_cost_usd=0.17)]])
    h, _ = _harness_with_map(tmp_path, live)
    chat_id = h.send(None, "one")["chat"]["id"]
    h.send(chat_id, "two")
    state = h.manager.map_state()
    assert [r["cost"] for r in state["recent"]] == [pytest.approx(0.09), pytest.approx(0.08)]
    assert state["today"]["cost"] == pytest.approx(0.17)


def test_origin_reads_the_current_juno_header() -> None:
    text = "Juno · Pat Example in #product-dataingest\n\n> @Juan Nunez Juno, why is this empty?"
    assert origin_of(text) == {"who": "Pat Example", "where": "#product-dataingest", "via": "slack"}
    assert origin_of("Juno · Pat Example in Slack\n\n> hi")["where"] == "Slack"
    assert origin_of("I asked Juno · Bo in #x about it")["via"] == "app"  # only at the start


# -- the History space -------------------------------------------------------
def test_manager_logs_each_finished_reply_for_the_history(tmp_path: Path) -> None:
    from vaultnotes.claude_runs import RunLog

    done = threading.Event()
    lines = [line(INIT),
             line(main_msg("m1", USAGE, tool("a1", "Agent", description="Look up patient 12", subagent_type="Explore"))),
             line(sub_msg("s1", "a1", tool("s1t", "Grep", pattern="x"))),
             line(result_for("a1")), line(RESULT)]
    root = tmp_path / "notes"
    root.mkdir()
    log = RunLog(tmp_path / "claude-runs.jsonl")
    manager = ClaudeManager(lambda *_: None, spawn=lambda *a: FakeProcess(lines), find=lambda: "claude",
                            kill=lambda p: p.kill(), queue_root=tmp_path / "q", permit_root=tmp_path / "p",
                            on_map=lambda s: done.set() if s["status"] not in ("working", "ask") else None,
                            run_log=log)
    project = manager.save_project(None, "Support", "")
    text = "Juno · Ana Ruiz in #support\n\n> why did PA 12 fail"
    chat_id = manager.send(None, text, cwd=root, encrypted_dir=root / "vaults" / "encrypted", notes_root=root,
                           project_id=project["id"])["chat"]["id"]
    assert done.wait(5), "the reply never ended"

    raw = (tmp_path / "claude-runs.jsonl").read_text(encoding="utf-8")
    assert "PA 12" not in raw and "patient" not in raw and "Look up" not in raw  # no titles or text on disk
    [row] = manager.run_history()
    assert row["chat"] == chat_id and row["status"] == "replied" and row["cost"] == 0.5 and row["exact"]
    assert row["via"] == "slack" and row["who"] == "Ana Ruiz" and row["where"] == "#support"
    assert row["agents"] == [{"kind": "Explore", "ok": True, "ms": row["agents"][0]["ms"], "steps": 1}]
    assert row["model"] == "claude-opus-5-5" and row["tokens"]["output"] > 0 and row["context"]["used"] > 0
    assert row["title"] == manager._chat(chat_id).title and row["project"] == "Support"  # looked up now
    manager.forget(chat_id)
    assert manager.run_history()[0]["title"] is None  # removed chat: the row stays, without a title


def test_the_run_log_keeps_the_newest_and_skips_damaged_lines(tmp_path: Path) -> None:
    from vaultnotes.claude_runs import TRIM_SLACK, RunLog

    path = tmp_path / "runs.jsonl"
    log = RunLog(path, max_runs=3)
    for i in range(3 + TRIM_SLACK + 1):
        log.add({"chat": f"c{i}", "status": "replied", "cost": 0.1, "origin": {"via": "app", "who": "You"}})
    assert len(path.read_text(encoding="utf-8").splitlines()) == 3  # trimmed once well past the cap
    with path.open("a", encoding="utf-8") as f:
        f.write("not json\n")
    rows = log.read()
    assert [r["chat"] for r in rows] == [f"c{3 + TRIM_SLACK}", f"c{2 + TRIM_SLACK}", f"c{1 + TRIM_SLACK}"]
    assert rows[0]["who"] == "" and rows[0]["via"] == "app"  # a typed chat keeps no name
    assert RunLog(tmp_path / "missing.jsonl").read() == []


def test_a_run_record_holds_only_known_fields() -> None:
    from vaultnotes.claude_runs import record

    row = record({"chat": "c", "status": "weird", "cost": -1, "title": "secret", "tool": {"summary": "secret"},
                  "agents": [{"kind": "code-tracer", "label": "secret", "now": "secret", "ok": False, "ms": 5}]})
    assert "secret" not in json.dumps(row)
    assert row["status"] == "failed" and row["cost"] == 0.0 and row["agents"][0]["ok"] is False
