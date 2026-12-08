"""Windows notifications for permission pop-ups (vaultnotes.winnotify)."""

from __future__ import annotations

import xml.dom.minidom

from vaultnotes import winnotify
from vaultnotes.winnotify import AskNotifier, powershell_script, toast_xml


def test_toast_xml_is_valid_and_escaped():
    doc = toast_xml('A <b> & "chat"', "Bash")
    xml_doc = xml.dom.minidom.parseString(doc)  # raises when the escaping is wrong
    texts = [t.firstChild.data for t in xml_doc.getElementsByTagName("text")]
    assert texts[1] == 'A <b> & "chat": wants to use Bash'
    assert 'scenario="reminder"' in doc  # stays on screen until dismissed
    assert xml_doc.getElementsByTagName("action")  # reminder toasts need a button


def test_toast_text_is_shortened():
    xml = toast_xml("x" * 500, "y" * 500)
    assert "x" * winnotify.MAX_TEXT not in xml and "…" in xml


def test_powershell_script_quotes_single_quotes():
    script = powershell_script("<toast>it's</toast>", "permit-o'brien", 600)
    assert "LoadXml('<toast>it''s</toast>')" in script
    assert "$t.Tag='permit-o''brien'" in script
    assert "AddSeconds(600)" in script
    assert f"CreateToastNotifier('{winnotify.APP_ID}')" in script


def test_expiry_has_a_floor():
    assert "AddSeconds(30)" in powershell_script("<toast/>", "t", 0)


def _run_sync(notifier: AskNotifier, event: dict) -> None:
    notifier._notify(event)


def test_no_window_means_no_toast(monkeypatch):
    shown = []
    monkeypatch.setattr(winnotify, "find_window", lambda: None)
    monkeypatch.setattr(winnotify, "show_toast", lambda *a: shown.append(a))
    _run_sync(AskNotifier(), {"title": "t", "tool": "Bash"})
    assert shown == []


def test_window_in_front_means_no_toast(monkeypatch):
    shown = []
    monkeypatch.setattr(winnotify, "find_window", lambda: 42)
    monkeypatch.setattr(winnotify, "window_hidden", lambda hwnd: False)
    monkeypatch.setattr(winnotify, "show_toast", lambda *a: shown.append(a))
    _run_sync(AskNotifier(), {"title": "t", "tool": "Bash"})
    assert shown == []


def test_hidden_window_flashes_and_toasts_without_the_command(monkeypatch):
    shown, flashed = [], []
    monkeypatch.setattr(winnotify, "find_window", lambda: 42)
    monkeypatch.setattr(winnotify, "window_hidden", lambda hwnd: True)
    monkeypatch.setattr(winnotify, "flash", flashed.append)
    monkeypatch.setattr(winnotify, "show_toast", lambda *a: shown.append(a))
    _run_sync(AskNotifier(), {"chat": "c1", "title": "My chat", "tool": "Bash",
                              "summary": "sqlq MRN 123", "timeout": 600})
    assert flashed == [42]
    assert shown == [("My chat", "Bash", "permit-c1", 600)]
    assert "MRN" not in repr(shown)


def test_failure_is_logged_not_raised(monkeypatch):
    logged = []
    monkeypatch.setattr(winnotify, "find_window", lambda: 42)
    monkeypatch.setattr(winnotify, "window_hidden", lambda hwnd: True)
    monkeypatch.setattr(winnotify, "flash", lambda hwnd: None)

    def boom(*a):
        raise RuntimeError("no toasts here")

    monkeypatch.setattr(winnotify, "show_toast", boom)
    _run_sync(AskNotifier(log=logged.append), {"title": "t", "tool": "Bash"})
    assert logged and "no toasts here" in logged[0]


def test_disabled_does_nothing(monkeypatch):
    monkeypatch.setattr(winnotify, "find_window", lambda: (_ for _ in ()).throw(AssertionError("called")))
    AskNotifier(enabled=False).ask_shown({"title": "t"})


def test_api_emit_notifies_only_for_permission_pop_ups(tmp_path, monkeypatch):
    from vaultnotes import api as api_module
    from vaultnotes.backup.gdrive_auth import TokenStore
    from vaultnotes.config import Config

    cfg = Config(settings_path=tmp_path / "settings.json")
    cfg.data["notes_root"] = str(tmp_path / "notes")
    cfg.save()
    cfg.ensure_folders()
    api = api_module.Api(config=cfg, app_dir=tmp_path / "appdata", drive_store=TokenStore(memory=True))
    monkeypatch.setattr(api_module, "emit_event", lambda *a: None)
    seen = []
    api.ask_notifier.ask_shown = seen.append
    api._emit("claude_event", {"kind": "text", "chat": "c"})
    api._emit("claude_event", {"kind": "permission", "chat": "c", "tool": "Bash"})
    api._emit("claude_map", {"kind": "permission"})
    assert [e["kind"] for e in seen] == ["permission"]
