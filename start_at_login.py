"""Open Finger Mouse, already running, when this person signs in to the computer.

For the current user only, with each system's ordinary place for it, so it also
shows (and can be turned off) in the system's own list of start-up apps.
"""

from __future__ import annotations

import os
import plistlib
import sys
from pathlib import Path

from app_version import APP_NAME

START_FLAG = "--start"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
LABEL = "org.codeadifference.fingermouse"


def command() -> list[str]:
    if getattr(sys, "frozen", False):
        return [os.environ.get("APPIMAGE") or sys.executable, START_FLAG]
    python = Path(sys.executable)
    windowless = python.with_name("pythonw.exe")
    return [str(windowless if windowless.exists() else python),
            str(Path(__file__).resolve().with_name("Finger_tracker.py")), START_FLAG]


def _file() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "autostart" / "finger-mouse.desktop"


def enable() -> None:
    """Raises OSError if the system won't allow it."""
    if sys.platform == "win32":
        import subprocess
        import winreg
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, subprocess.list2cmdline(command()))
        return
    path = _file()
    path.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform == "darwin":
        path.write_bytes(plistlib.dumps({"Label": LABEL, "ProgramArguments": command(), "RunAtLoad": True}))
        return
    words = " ".join('"' + w.replace("\\", "\\\\").replace('"', '\\"') + '"' for w in command())
    path.write_text(f"[Desktop Entry]\nType=Application\nName={APP_NAME}\nExec={words}\n", encoding="utf-8")


def disable() -> None:
    if sys.platform == "win32":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, APP_NAME)
        except FileNotFoundError:
            pass
        return
    _file().unlink(missing_ok=True)
