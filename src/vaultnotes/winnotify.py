"""Windows notifications for permission pop-ups when VaultNotes is not in front.

A pop-up inside a minimized window is invisible, so it used to time out with
nobody seeing it.  When one appears and the window is minimized or behind
another app, this:

* flashes the VaultNotes taskbar button until the window comes back, and
* shows a Windows notification ("toast") that stays in the Notification
  Center until the pop-up would expire.

The toast says only which chat asks and for which tool, never the command or
file (those can hold PHI and Windows keeps toasts in its own database).

The toast is shown by a hidden Windows PowerShell (its WinRT toast API needs no
extra Python package).  Toasts need an AppUserModelID: an unpackaged app
registers one under ``HKCU\\Software\\Classes\\AppUserModelId``.  Everything
here is best effort: a failure is logged and never breaks the pop-up itself.
"""

from __future__ import annotations

import base64
import ctypes
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Callable
from xml.sax.saxutils import escape

APP_ID = "VaultNotes.App"
APP_NAME = "VaultNotes"
#: Longest chat title / tool name put in a toast.
MAX_TEXT = 80

_lock = threading.Lock()
_registered = False


def _icon_path() -> Path | None:
    here = Path(__file__).resolve().parent
    for candidate in (here / "vaultnotes.png", here.parents[1] / "packaging" / "vaultnotes.png"):
        if candidate.is_file():
            return candidate
    return None


def _short(text: Any) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 1] + "…"


def toast_xml(chat_title: str, tool: str) -> str:
    """The toast: who asks and for what.  ``reminder`` keeps it on screen until dismissed."""
    title = escape(_short(chat_title) or "Claude chat")
    tool = escape(_short(tool) or "a tool")
    return (
        '<toast scenario="reminder">'
        "<visual><binding template=\"ToastGeneric\">"
        "<text>Claude is waiting for your OK</text>"
        f"<text>{title}: wants to use {tool}</text>"
        "<text>Open VaultNotes to allow or deny.</text>"
        "</binding></visual>"
        '<actions><action content="Dismiss" arguments="dismiss" activationType="system"/></actions>'
        "</toast>"
    )


def powershell_script(xml: str, tag: str, expire_seconds: int) -> str:
    """Windows PowerShell 5.1 script that shows *xml* as a toast for :data:`APP_ID`."""
    def lit(s: str) -> str:  # single-quoted PowerShell string
        return "'" + s.replace("'", "''") + "'"

    return (
        "$ErrorActionPreference='Stop';"
        "[void][Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,ContentType=WindowsRuntime];"
        "[void][Windows.Data.Xml.Dom.XmlDocument,Windows.Data.Xml.Dom,ContentType=WindowsRuntime];"
        "$x=New-Object Windows.Data.Xml.Dom.XmlDocument;"
        f"$x.LoadXml({lit(xml)});"
        "$t=New-Object Windows.UI.Notifications.ToastNotification $x;"
        f"$t.Tag={lit(tag[:64])};$t.Group='permit';"
        f"$t.ExpirationTime=[DateTimeOffset]::Now.AddSeconds({max(30, int(expire_seconds))});"
        f"[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier({lit(APP_ID)}).Show($t)"
    )


def register_app_id() -> None:
    """Register :data:`APP_ID` (name + icon) for the current user, once per run."""
    global _registered
    with _lock:
        if _registered:
            return
        import winreg

        key = winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"Software\Classes\AppUserModelId\{APP_ID}")
        try:
            winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, APP_NAME)
            icon = _icon_path()
            if icon is not None:
                winreg.SetValueEx(key, "IconUri", 0, winreg.REG_SZ, str(icon))
        finally:
            winreg.CloseKey(key)
        _registered = True


# -- the window ----------------------------------------------------------
class _FLASHWINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("hwnd", ctypes.c_void_p), ("dwFlags", ctypes.c_uint),
                ("uCount", ctypes.c_uint), ("dwTimeout", ctypes.c_uint)]


FLASHW_TRAY = 0x2
FLASHW_TIMERNOFG = 0xC  # keep flashing until the window comes to the front


def find_window(title: str = APP_NAME) -> int | None:
    """This process's visible top-level window called *title* (pywebview's main window)."""
    user32 = ctypes.windll.user32
    pid = os.getpid()
    found: list[int] = []
    proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def check(hwnd: int, _lparam: int) -> bool:
        owner = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(owner))
        if owner.value != pid or not user32.IsWindowVisible(ctypes.c_void_p(hwnd)):
            return True
        buf = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(ctypes.c_void_p(hwnd), buf, 256)
        if buf.value == title:
            found.append(hwnd)
            return False
        return True

    user32.EnumWindows(proc(check), 0)
    return found[0] if found else None


def window_hidden(hwnd: int) -> bool:
    """True when the window is minimized or another window is in front."""
    user32 = ctypes.windll.user32
    user32.GetForegroundWindow.restype = ctypes.c_void_p
    return bool(user32.IsIconic(ctypes.c_void_p(hwnd))) or user32.GetForegroundWindow() != hwnd


def flash(hwnd: int) -> None:
    info = _FLASHWINFO(ctypes.sizeof(_FLASHWINFO), hwnd, FLASHW_TRAY | FLASHW_TIMERNOFG, 0, 0)
    ctypes.windll.user32.FlashWindowEx(ctypes.byref(info))


def show_toast(chat_title: str, tool: str, tag: str, expire_seconds: int) -> None:
    """Show the toast through a hidden Windows PowerShell; raises when it fails."""
    register_app_id()
    script = powershell_script(toast_xml(chat_title, tool), tag, expire_seconds)
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    done = subprocess.run(
        [str(powershell), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-WindowStyle", "Hidden", "-EncodedCommand", encoded],
        capture_output=True, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if done.returncode != 0:
        raise RuntimeError(done.stderr.decode("utf-8", "replace").strip()[-300:] or f"exit {done.returncode}")


class AskNotifier:
    """Tells the user about a new permission pop-up when the window can't be seen."""

    def __init__(self, log: Callable[[str], None] | None = None, *,
                 enabled: bool = sys.platform == "win32") -> None:
        self.log = log or (lambda _msg: None)
        self.enabled = enabled

    def ask_shown(self, event: dict[str, Any]) -> None:
        """Called with each ``permission`` claude_event; returns at once (work runs on a thread)."""
        if not self.enabled:
            return
        threading.Thread(target=self._notify, args=(dict(event),), name="VaultNotes-ask-notify",
                         daemon=True).start()

    def _notify(self, event: dict[str, Any]) -> None:
        try:
            hwnd = find_window()
            if hwnd is None or not window_hidden(hwnd):
                return  # no window (tests, closing) or the user is looking at it: the pop-up is enough
            flash(hwnd)
            show_toast(str(event.get("title") or ""), str(event.get("tool") or ""),
                       f"permit-{event.get('chat', '')}", int(event.get("timeout") or 600))
        except Exception as e:  # noqa: BLE001 - a notification must never break the pop-up
            self.log(f"could not show the Windows notification: {type(e).__name__}: {e}")
