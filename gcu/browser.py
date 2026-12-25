"""A browser's own functions while the person is in another window of the same browser.

Its shortcuts, its address bar and its search bar work only in the window that is active, and that is
the person's then. So its commands are given to the window as messages, an address is opened the way
a link in another program is, and a page is searched through UI Automation. The person's window stays
the active one all the time.
"""

from __future__ import annotations

import ctypes
import os
import pathlib
import re
import subprocess
import time
from ctypes import wintypes

from . import background, winapi
from .unseen import held_back

KNOWN = ("msedge.exe", "chrome.exe")  # the others have not been tried
PRIVATE = ("inprivate", "incognito", "无痕", "隐身", "無痕")  # part of the title; a link never opens in such a window


def _keys(text: str) -> set[frozenset[int]]:
    return {frozenset(winapi.parse_combo(k)) for k in text.split()}


def _commands(text: str) -> dict[frozenset[int], int]:
    return {k: int(n) for keys, n in (part.split(":") for part in text.split()) for k in _keys(keys.replace(",", " "))}


NEW_TAB, CLOSE_TAB, FIRST_TAB = 34014, 34015, 34018
# The numbers of its commands (chrome_command_ids.h). No page gets to see these keys ...
ALWAYS = _commands("ctrl+t:34014 ctrl+w,ctrl+f4:34015 ctrl+tab,ctrl+pagedown:34016 ctrl+shift+tab,ctrl+pageup:34017 "
                   "ctrl+shift+t:34028 ctrl+n:34000")
# ... and what editors in a page make of the others comes first.
ELSE = _commands("alt+left:33000 alt+right:33001 f5,ctrl+r:33002 ctrl+f5,ctrl+shift+r:33007 ctrl+plus:38001 ctrl+0:38002 "
                 "ctrl+minus:38003 ctrl+u:35002 ctrl+p:35003 f11:34030 "
                 + " ".join("ctrl+%d:%d" % (n, 34017 + n) for n in range(1, 10)))
# In Chrome these open a page, in Edge a bubble that takes the front.
IN_CHROME = _commands("ctrl+h:40010 ctrl+j:40012 ctrl+shift+o:40011")
ADDRESS, ALSO_ADDRESS, SEARCH = _keys("ctrl+l alt+d f6"), _keys("ctrl+k ctrl+e"), _keys("ctrl+f")
ONWARD, BACK = _keys("enter f3 ctrl+g"), _keys("shift+enter shift+f3 ctrl+shift+g")
# These take the real keyboard: what they open closes when its window is not the active one, and the developer
# tools do not come with their number.
REAL = _keys("ctrl+d ctrl+h ctrl+j ctrl+o ctrl+shift+o ctrl+shift+a ctrl+shift+delete alt+f alt+e f12 ctrl+shift+i ctrl+shift+j")

_tabbed: dict[int, bool] = {}


def is_known(uia, hwnd: int) -> bool:
    """Is this a window with tabs of a browser whose commands are known?"""
    if not background.is_browser(hwnd) or winapi.process_name(winapi.window_pid(hwnd)).lower() not in KNOWN:
        return False
    if hwnd not in _tabbed:  # asked once: in full screen it shows no tabs, and a long page makes this slow
        _tabbed[hwnd] = tabs(uia, hwnd) > 0
    return _tabbed[hwnd]


def tabs(uia, hwnd: int) -> int:
    """How many tabs a window has. That of an installed web app has none, but an address bar out of sight."""
    i = uia.iuia
    try:
        named = [i.CreatePropertyCondition(30012, name) for name in ("EdgeTab", "Tab")]  # ClassName
        return i.ElementFromHandle(hwnd).FindAll(4, i.CreateOrCondition(*named)).Length
    except Exception:  # noqa: BLE001
        return 0


def address_bar(uia, hwnd: int):
    i = uia.iuia
    try:
        return i.ElementFromHandle(hwnd).FindFirst(4, i.CreatePropertyCondition(30012, "OmniboxViewViews")) or None
    except Exception:  # noqa: BLE001
        return None


def url(uia, hwnd: int) -> str:
    """The whole address of the page that a window shows. The address bar leaves out the beginning."""
    i = uia.iuia
    try:
        page = i.ElementFromHandle(hwnd).FindFirst(4, i.CreatePropertyCondition(30003, 50030))  # Document
        return background._pattern(uia, page, background.VALUE).CurrentValue or ""
    except Exception:  # noqa: BLE001
        return ""


def _is_empty(uia, hwnd: int) -> bool:
    """Does it show a new, empty tab?"""
    try:
        return not background._pattern(uia, address_bar(uia, hwnd), background.VALUE).CurrentValue
    except Exception:  # noqa: BLE001
        return False


def command(hwnd: int, number: int) -> None:
    """Do what a shortcut does, without the keys. The browser takes the numbers of its commands like those in
    the menu of its title bar."""
    with background.as_active(hwnd):
        winapi.user32.PostMessageW(wintypes.HWND(hwnd), 0x0112, number, 0)  # WM_SYSCOMMAND


def number(hwnd: int, key: frozenset[int], own: bool) -> int:
    """The number of the command for a shortcut, 0 if there is none. With own, an editor in the page has the keys."""
    more = IN_CHROME if winapi.process_name(winapi.window_pid(hwnd)).lower() == "chrome.exe" else {}
    return ALWAYS.get(key) or (0 if own else ELSE.get(key) or more.get(key, 0))


def address(text: str) -> str:
    """What the address bar would open for a text: an address, or "? " and what to search for. "" for what
    another program cannot open."""
    text = " ".join(text.split())
    if re.match(r"[a-z]:[\\/]", text, re.I):
        return pathlib.PureWindowsPath(text).as_uri()
    if re.fullmatch(r"(localhost|\d{1,3}(\.\d{1,3}){3}|[\w-]+(\.[\w-]+)*\.[^\W\d_]{2,})(:\d+)?([/?#].*)?", text, re.I):
        text = "http://" + text
    if re.match(r"(https?|file)://\S", text, re.I):
        return text.replace(" ", "%20").replace('"', "%22")
    own = r"(about|blob|chrome|chrome-\w+|data|edge|extension|javascript|mailto|ms-[\w-]+|read|tel|view-source):"
    return "" if not text or re.match(own, text, re.I) else "? " + text


def _arguments(pid: int) -> list[str]:
    split, n = ctypes.windll.shell32.CommandLineToArgvW, ctypes.c_int()
    split.argtypes, split.restype = (wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)), ctypes.POINTER(wintypes.LPWSTR)
    line = winapi.command_line(pid)
    found = split(line, ctypes.byref(n)) if line else None
    return [found[i] for i in range(n.value)] if found else []


def go(uia, hwnd: int, text: str) -> str:
    """Open what would be typed into the address bar, in a new tab of this window; an empty one makes way for it.
    Links from elsewhere open in the window that was the active one last, and it is told that it is that.
    Returns the address, or "" if it takes the address bar itself."""
    what, was = address(text), winapi._title(hwnd)
    line = _arguments(winapi.window_pid(hwnd))
    if not what or not line or not os.path.isfile(line[0]) or any(w in was.lower() for w in PRIVATE):
        return ""
    line = line[:1] + [a for a in line[1:] if a.lower().startswith("--user-data-dir=")] + [what]
    quiet = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=7)
    empty = _is_empty(uia, hwnd)
    alone = empty and tabs(uia, hwnd) < 2
    if empty and not alone:
        command(hwnd, CLOSE_TAB)
        time.sleep(0.2)
        was = winapi._title(hwnd)
    background._unmark(hwnd)
    with held_back(hwnd):  # it would come to the front with the new tab
        winapi.tell_active(hwnd, False)  # only a change counts
        winapi.tell_active(hwnd)
        background._taken(hwnd)
        subprocess.Popen(line, startupinfo=quiet, creationflags=0x00000008 | 0x00000200)  # detached, own group
        end = time.time() + 4
        while winapi._title(hwnd) == was and time.time() < end:
            time.sleep(0.01)
        time.sleep(0.1)
    background._unmark(hwnd)
    background._tell_theirs(hwnd)
    if alone and winapi._title(hwnd) != was:
        command(hwnd, FIRST_TAB)
        command(hwnd, CLOSE_TAB)
    return what


def fill_bar(uia, hwnd: int, text: str) -> str | None:
    """Show a text in the address bar, so that an observation shows it there. Returns what it showed before."""
    try:
        p = background._pattern(uia, address_bar(uia, hwnd), background.VALUE)
        was = p.CurrentValue
        p.SetValue(text)
        return was
    except Exception:  # noqa: BLE001 - nothing depends on it
        return None


def places(uia, page, text: str) -> list:
    """The places in a web page where a text stands, from top to bottom, also those that are out of sight."""
    i, found = uia.iuia, []
    cache = i.CreateCacheRequest()
    for p in (30005, 30045, 30003, 30001):  # Name, Value, ControlType, BoundingRectangle
        cache.AddProperty(p)
    has = lambda p: i.CreatePropertyConditionEx(p, text, 3)  # ignore case, as a part of it
    hits = getattr(page, "el", page).FindAllBuildCache(4, i.CreateOrCondition(has(30005), has(30045)), cache)
    for n in range(hits.Length):
        el = hits.GetElement(n)
        r = el.CachedBoundingRectangle
        rect = (r.left, r.top, r.right, r.bottom)
        if rect[2] <= rect[0] or rect[3] <= rect[1]:
            continue
        if found and all(abs(a - b) <= 8 for a, b in zip(rect, found[-1][1])):
            found.pop()  # a table cell, for example, and the text in it
        found.append((el, rect))
    return [el for el, _ in found]
