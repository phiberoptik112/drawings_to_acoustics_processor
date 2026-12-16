"""
Cross-platform helpers so the app behaves the same on Windows, macOS and Linux.
"""

import os
import subprocess
import sys

IS_WINDOWS = sys.platform == "win32"


def configure_stdio():
    """Make console output safe for non-ASCII text on every platform.

    The app prints status characters such as '✓' and '⚠'. On Windows, output
    that is redirected or piped uses the legacy ANSI code page (cp1252), which
    cannot encode them and raises UnicodeEncodeError. Windowed launches
    (pythonw.exe, a frozen .exe) have no console at all, so sys.stdout and
    sys.stderr are None.
    """
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name)
        if stream is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))
        elif hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                pass


def set_windows_app_id(app_id="AcousticSolutions.AcousticAnalysisTool"):
    """Give the process its own taskbar identity on Windows.

    Without this, Windows groups the window under python.exe and shows the
    Python icon in the taskbar. No-op on other platforms.
    """
    if not IS_WINDOWS:
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(app_id)
    except Exception:
        pass


def text_subprocess_kwargs():
    """Keyword arguments for subprocess.run() calls that capture text output.

    Forces UTF-8 on both sides of the pipe (Windows would otherwise decode with
    cp1252) and, on Windows, stops a console window flashing up when the GUI
    starts a helper script.
    """
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    kwargs = {"text": True, "encoding": "utf-8", "errors": "replace", "env": env}
    if IS_WINDOWS:
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return kwargs
