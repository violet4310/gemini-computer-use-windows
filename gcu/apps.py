"""Find and start programs by name (Start menu apps, programs on PATH, files, URLs)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time

_cache: tuple[float, list[dict]] | None = None


def start_apps() -> list[dict]:
    """Apps from the Start menu: [{'Name': ..., 'AppID': ...}], cached for 10 minutes."""
    global _cache
    if _cache and time.time() - _cache[0] < 600:
        return _cache[1]
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-StartApps | ConvertTo-Json -Compress"],
            capture_output=True, timeout=30, creationflags=0x08000000,
        )
        apps = json.loads(out.stdout.decode("utf-8", "replace") or "[]")
        if isinstance(apps, dict):
            apps = [apps]
    except Exception:
        apps = []
    _cache = (time.time(), apps)
    return apps


def _words(s: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+|[^\W\da-z_]+", s))  # "wps文字" is two words


def _score(query: str, name: str) -> int:
    """How well a program's name fits: 60 or more is good enough to start it, less is a hint."""
    q, n = query.lower().strip(), name.lower().strip()
    if q == n:
        return 100
    if n.startswith(q):
        return 80
    if q in n:
        return 60
    qw, nw = _words(q), _words(n)
    if nw and nw <= qw and qw - nw <= {"microsoft", "google", "adobe", "windows"}:
        return 70  # "Microsoft Excel" for "Excel"
    if qw and qw <= nw:
        return 50
    return 20 if qw & nw else 0


def find(query: str, limit: int = 8) -> list[dict]:
    scored = [(_score(query, a.get("Name", "")), a) for a in start_apps()]
    scored = [x for x in scored if x[0] > 0]
    scored.sort(key=lambda x: (-x[0], len(x[1].get("Name", ""))))
    return [a for _, a in scored[:limit]]


def _startfile(target: str, show: int = 1) -> None:
    """os.startfile on its own single-threaded COM thread.

    ShellExecute can hang when called from a multithreaded COM thread,
    which is what the desktop worker uses for UI Automation. The program starts in the user's
    folder, not in this one's.
    """
    import ctypes
    import threading

    import comtypes

    err: list[BaseException] = []
    folder = os.path.dirname(target) if os.path.isfile(target) else ""
    # Whether Ctrl+C is ignored is passed on to every program started from here, and to what
    # is run in a terminal.
    ctypes.windll.kernel32.SetConsoleCtrlHandler(None, False)

    def run():
        comtypes.CoInitializeEx(comtypes.COINIT_APARTMENTTHREADED)
        try:
            os.startfile(target, cwd=folder or os.path.expanduser("~"), show_cmd=show)
        except BaseException as ex:  # noqa: BLE001
            err.append(ex)
        finally:
            comtypes.CoUninitialize()

    t = threading.Thread(target=run, name="gcu-launch", daemon=True)
    t.start()
    t.join(20)
    if t.is_alive():
        raise TimeoutError("Windows did not finish starting %r within 20 seconds" % target)
    if err:
        raise err[0]


def _default_browser() -> str:
    """The program that opens web addresses ("" if unknown)."""
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice") as k:
            prog = winreg.QueryValueEx(k, "ProgId")[0]
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, prog + r"\shell\open\command") as k:
            command = winreg.QueryValueEx(k, "")[0]
        exe = re.match(r'"([^"]+)"|(\S+)', command)
        exe = exe.group(1) or exe.group(2)
        return exe if os.path.exists(exe) else ""
    except (OSError, AttributeError):
        return ""


def _new_browser_window(url: str) -> bool:
    """Open an address in a browser window of its own: the plain way puts a new tab into the
    window the person is reading in."""
    exe = _default_browser()
    known = {"chrome.exe": "--new-window", "msedge.exe": "--new-window", "brave.exe": "--new-window",
             "vivaldi.exe": "--new-window", "firefox.exe": "-new-window"}
    switch = known.get(os.path.basename(exe).lower())
    if not switch:
        return False
    info = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=7)
    subprocess.Popen([exe, switch, url], startupinfo=info, creationflags=0x00000008 | 0x00000200)  # detached, own group
    return True


def launch(name: str, quiet: bool = False) -> str:
    """Start a program. Returns a short description of what was started. With quiet it starts
    minimized, if it is a program that allows that."""
    show = 7 if quiet else 1  # SW_SHOWMINNOACTIVE, SW_SHOWNORMAL
    name = name.strip().strip('"')
    if re.match(r"^(https?|mailto|ms-settings):", name, re.I):
        if not (quiet and name.lower().startswith("http") and _new_browser_window(name)):
            _startfile(name, show)
        return "opened %s" % name
    if os.path.exists(name):
        _startfile(name, show)
        return "opened %s" % name
    matches = find(name)
    fits = _score(name, matches[0]["Name"]) if matches else 0
    if 60 <= fits < 80 and (shutil.which(name) or "").lower().endswith(".exe"):
        fits = 0  # "cmd" is that program, not the Start menu's "Git CMD"
    if fits >= 60:
        app = matches[0]
        target = "shell:AppsFolder\\" + app["AppID"]
        if quiet:
            _startfile(target, show)
        else:
            subprocess.Popen(["explorer.exe", target], creationflags=0x08000000)
        return "started Start-menu app \"%s\"" % app["Name"]
    try:
        _startfile(name, show)  # programs on PATH / App Paths, e.g. notepad, calc, mspaint
        return "started %s" % name
    except OSError:
        pass
    hint = ", ".join('"%s"' % a["Name"] for a in matches) if matches else "none"
    raise LookupError("No program called \"%s\" was found. Similar Start-menu apps: %s" % (name, hint))
