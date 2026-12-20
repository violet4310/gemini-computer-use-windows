"""Find and start programs by name (Start menu apps, programs on PATH, files, URLs)."""

from __future__ import annotations

import json
import os
import re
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


def _score(query: str, name: str) -> int:
    q, n = query.lower().strip(), name.lower().strip()
    if q == n:
        return 100
    if n.startswith(q):
        return 80
    if q in n:
        return 60
    qw = set(re.findall(r"\w+", q))
    nw = set(re.findall(r"\w+", n))
    if qw and qw <= nw:
        return 50
    return 0


def find(query: str, limit: int = 8) -> list[dict]:
    scored = [(_score(query, a.get("Name", "")), a) for a in start_apps()]
    scored = [x for x in scored if x[0] > 0]
    scored.sort(key=lambda x: (-x[0], len(x[1].get("Name", ""))))
    return [a for _, a in scored[:limit]]


def _startfile(target: str) -> None:
    """os.startfile on its own single-threaded COM thread.

    ShellExecute can hang when called from a multithreaded COM thread,
    which is what the desktop worker uses for UI Automation.
    """
    import threading

    import comtypes

    err: list[BaseException] = []

    def run():
        comtypes.CoInitializeEx(comtypes.COINIT_APARTMENTTHREADED)
        try:
            os.startfile(target)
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


def launch(name: str) -> str:
    """Start a program. Returns a short description of what was started."""
    name = name.strip().strip('"')
    if re.match(r"^(https?|mailto|ms-settings):", name, re.I):
        _startfile(name)
        return "opened %s" % name
    if os.path.exists(name):
        _startfile(name)
        return "opened %s" % name
    matches = find(name)
    if matches and _score(name, matches[0]["Name"]) >= 60:
        app = matches[0]
        subprocess.Popen(["explorer.exe", "shell:AppsFolder\\" + app["AppID"]], creationflags=0x08000000)
        return "started Start-menu app \"%s\"" % app["Name"]
    try:
        _startfile(name)  # programs on PATH / App Paths, e.g. notepad, calc, mspaint
        return "started %s" % name
    except OSError:
        pass
    hint = ", ".join('"%s"' % a["Name"] for a in matches) if matches else "none"
    raise LookupError("No program called \"%s\" was found. Similar Start-menu apps: %s" % (name, hint))
