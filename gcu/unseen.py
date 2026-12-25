"""Windows that work without being seen.

A browser stops drawing while other windows cover it completely, and a minimized window takes
no input at all. Such a window is made fully transparent here, lets the mouse through and stays
above the others: it goes on working, and the person neither sees nor feels it. It is a normal
window again as soon as the person opens it themselves (taskbar, Alt+Tab) or when it has not
been used for a while. WPF programs do not allow this. They are worked in behind the person's
window, and so that nothing of them comes up over it, their menus and dialogs are kept there too.

The windows are listed in state/unseen-<process id>.json. A small helper process
(python -m gcu.unseen) outlives this program and puts them right if it is killed.
"""

from __future__ import annotations

import atexit
import contextlib
import ctypes
import glob
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from ctypes import wintypes

from . import winapi

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LISTS = os.path.join(ROOT, "state", "unseen-%s.json")
KEEP = 120  # seconds a window stays unseen after its last use

LAYERED, CLICK_THROUGH, TOPMOST, ALPHA = 0x80000, 0x20, 0x8, 0x2
CHILD = 0x40000000  # WS_CHILD
NOSIZE_NOMOVE_NOACTIVATE = 0x0001 | 0x0002 | 0x0010

_u = ctypes.WinDLL("user32", use_last_error=True)
_u.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
_u.SetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int, ctypes.c_long)
_u.GetLayeredWindowAttributes.argtypes = (wintypes.HWND, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
_u.SetLayeredWindowAttributes.argtypes = (wintypes.HWND, wintypes.DWORD, wintypes.BYTE, wintypes.DWORD)
_u.SetWindowPos.argtypes = (wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT)
_u.GetWindow.argtypes = (wintypes.HWND, wintypes.UINT)
_u.GetWindow.restype = wintypes.HWND
_u.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
_u.IsIconic.argtypes = _u.IsWindow.argtypes = _u.IsWindowVisible.argtypes = (wintypes.HWND,)


_EVENT = ctypes.WINFUNCTYPE(None, wintypes.HANDLE, wintypes.DWORD, wintypes.HWND, wintypes.LONG, wintypes.LONG,
                            wintypes.DWORD, wintypes.DWORD)
_u.SetWinEventHook.argtypes = (wintypes.UINT, wintypes.UINT, wintypes.HANDLE, _EVENT, wintypes.DWORD, wintypes.DWORD, wintypes.UINT)
_u.SetWinEventHook.restype = wintypes.HANDLE
_u.UnhookWinEvent.argtypes = (wintypes.HANDLE,)


class WINDOWPLACEMENT(ctypes.Structure):
    _fields_ = [("length", wintypes.UINT), ("flags", wintypes.UINT), ("showCmd", wintypes.UINT),
                ("ptMinPosition", wintypes.POINT), ("ptMaxPosition", wintypes.POINT), ("rcNormalPosition", wintypes.RECT)]


def _was_maximized(hwnd: int) -> bool:
    """Would opening this minimized window maximize it?"""
    p = WINDOWPLACEMENT(length=ctypes.sizeof(WINDOWPLACEMENT))
    return bool(_u.GetWindowPlacement(wintypes.HWND(hwnd), ctypes.byref(p)) and p.flags & 2)  # WPF_RESTORETOMAXIMIZED


def _minimize(hwnd: int, maximized: bool) -> None:
    """Minimize without touching the focus; opening it later maximizes it if it did before."""
    p = WINDOWPLACEMENT(length=ctypes.sizeof(WINDOWPLACEMENT))
    if maximized and _u.GetWindowPlacement(wintypes.HWND(hwnd), ctypes.byref(p)):
        p.flags, p.showCmd = 2, 7  # SW_SHOWMINNOACTIVE
        _u.SetWindowPlacement(wintypes.HWND(hwnd), ctypes.byref(p))
    _u.ShowWindow(hwnd, 7)


def _set_ex(hwnd: int, ex: int) -> None:
    _u.SetWindowLongW(hwnd, -20, ctypes.c_long(ex & 0xFFFFFFFF).value)


def _place(hwnd: int, after: int, at_once: bool = False) -> None:
    """Put a window behind another one. With at_once its program is not asked first: a busy
    one would let us wait."""
    _u.SetWindowPos(hwnd, after, 0, 0, 0, 0, NOSIZE_NOMOVE_NOACTIVATE | (0x0400 if at_once else 0))  # SWP_NOSENDCHANGING


_gdi = ctypes.windll.gdi32
_gdi.CreateRectRgn.restype = wintypes.HRGN
_u.SetWindowRgn.argtypes = (wintypes.HWND, wintypes.HRGN, wintypes.BOOL)


def _cut(hwnd: int, away: bool, but: tuple[int, int] | None = None) -> None:
    """Take away the whole visible area of a window (but for one pixel), or give it back."""
    x, y, r = 0, 0, wintypes.RECT()
    if but and _u.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(r)):
        x, y = but[0] - r.left, but[1] - r.top
    _u.SetWindowRgn(hwnd, _gdi.CreateRectRgn(x, y, x + bool(but), y + bool(but)) if away else None, True)


def _over(hwnd: int) -> int:
    """The next window above this one that has nothing to do with it, 0 if there is none."""
    h = hwnd
    while h := _u.GetWindow(h, 3):  # GW_HWNDPREV
        if _u.IsWindowVisible(h) and winapi.window_pid(h) != winapi.window_pid(hwnd):
            return h
    return 0


@contextlib.contextmanager
def held_back(hwnd: int):
    """Meanwhile a window does not come to the front, whatever its program asks for: Windows never does
    that with a child window, and it goes by the style."""
    already = _u.GetWindowLongW(hwnd, -16) & CHILD
    try:
        _u.SetWindowLongW(hwnd, -16, _u.GetWindowLongW(hwnd, -16) | CHILD)
        yield
    finally:
        if not already:
            _u.SetWindowLongW(hwnd, -16, _u.GetWindowLongW(hwnd, -16) & ~CHILD)


def _put_right(hwnd: int, was: dict) -> None:
    """Make it the window it was before."""
    if not _u.IsWindow(hwnd) or winapi.window_pid(hwnd) != was["pid"]:
        return
    if _u.GetWindowLongW(hwnd, -16) & CHILD:  # this program was ended just then
        _u.SetWindowLongW(hwnd, -16, _u.GetWindowLongW(hwnd, -16) & ~CHILD)
    if "veiled" in was:
        _cut(hwnd, False)
        return
    if winapi.top_level(winapi.foreground()) != hwnd:
        if not was["ex"] & TOPMOST:
            _place(hwnd, -2)  # not topmost any more ...
            _place(hwnd, 1)  # ... and behind the others
        if was["minimized"] and _u.IsWindowVisible(hwnd):
            _minimize(hwnd, was["maximized"])
    else:
        if not was["ex"] & TOPMOST:
            _place(hwnd, -2)
        if was["minimized"] and was["maximized"]:
            _u.ShowWindow(hwnd, 3)  # SW_MAXIMIZE
    if was["ex"] & LAYERED:
        _u.SetLayeredWindowAttributes(hwnd, was["key"], was["alpha"], was["flags"])
    _set_ex(hwnd, (_u.GetWindowLongW(hwnd, -20) & ~(LAYERED | CLICK_THROUGH)) | (was["ex"] & (LAYERED | CLICK_THROUGH)))


def _release(hwnd: int) -> None:
    """Take the focus that a window has within its program, as when the person goes on elsewhere. Otherwise
    a chat, for example, thinks that somebody is reading it and reports no new messages."""
    if not _u.IsWindow(hwnd) or winapi.top_level(winapi.foreground()) == hwnd:
        return
    if winapi.active_in(hwnd) != hwnd:  # it only thinks so (background.as_active), or it has none
        if winapi.web_views(hwnd):
            winapi.user32.PostMessageW(wintypes.HWND(hwnd), 0x0006, 0, 0)  # WM_ACTIVATE
        return
    me, thread = winapi.kernel32.GetCurrentThreadId(), _u.GetWindowThreadProcessId(wintypes.HWND(hwnd), None)
    winapi.lock_front(True, "release")  # or else the window that gets the focus may come to the front with it
    other = winapi.user32.CreateWindowExW(0, "STATIC", None, 0x80000000, 0, 0, 0, 0, None, None, None, None)  # WS_POPUP, not shown
    try:
        # A browser may want to be the active window again, at once.
        with held_back(hwnd) if winapi._class(hwnd).startswith("Chrome_WidgetWin") else contextlib.nullcontext():
            if other and winapi.user32.AttachThreadInput(me, thread, True):
                winapi.user32.SetFocus(wintypes.HWND(other))
                winapi.user32.AttachThreadInput(me, thread, False)
            winapi.user32.DestroyWindow(wintypes.HWND(other))
            time.sleep(0.2)
    finally:
        winapi.lock_front(False, "release")


def _write(windows: dict) -> None:
    """Keep the list of this program's unseen windows."""
    file = LISTS % os.getpid()
    if not windows:
        with contextlib.suppress(OSError):
            os.remove(file)
        return
    os.makedirs(os.path.dirname(file), exist_ok=True)
    with open(file + ".new", "w", encoding="utf-8") as f:
        json.dump(windows, f)
    os.replace(file + ".new", file)


def _running(pid: int) -> bool:
    h = winapi.kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not h:
        return False
    try:
        return winapi.kernel32.WaitForSingleObject(h, 0) != 0
    finally:
        winapi.kernel32.CloseHandle(h)


def tidy() -> int:
    """Put right the windows of programs that have ended. Returns how many there were."""
    n = 0
    for file in glob.glob(LISTS % "*"):
        if _running(int(re.search(r"(\d+)\.json$", file).group(1))):
            continue
        try:
            with open(file, encoding="utf-8") as f:
                windows = json.load(f)
        except (OSError, ValueError):
            windows = {}
        for hwnd, was in windows.items():
            _put_right(int(hwnd), was)
            n += 1
        with contextlib.suppress(OSError):
            os.remove(file)
    return n


def _elsewhere(hwnd: int) -> bool:
    """Is this window unseen already for another program of this kind? gsa and the server both
    use Gemini's window."""
    for file in glob.glob(LISTS % "*"):
        if os.path.normcase(file) != os.path.normcase(LISTS % os.getpid()):
            with contextlib.suppress(OSError, ValueError), open(file, encoding="utf-8") as f:
                if str(hwnd) in json.load(f):
                    return True
    return False


def _bare(hwnd: int) -> bool:
    """Would the person see part of this window now, if it were a normal one? Only sure where
    nothing but the desktop is."""
    l, t, r, b = winapi.window_rect(hwnd)
    vx, vy, vw, vh = winapi.virtual_screen()
    l, t, r, b = max(l, vx), max(t, vy), min(r, vx + vw), min(b, vy + vh)
    points = [(l + (r - l) * (2 * i + 1) // 20, t + (b - t) * (2 * j + 1) // 20) for i in range(10) for j in range(10)]
    return r > l and b > t and sum(winapi._class(winapi.window_at(*p)) in ("Progman", "WorkerW") for p in points) >= 6


class Unseen:
    def __init__(self, log=lambda msg: None):
        self.log = log
        self._all: dict[int, dict] = {}
        self._refused: set[int] = set()  # windows that do not allow it
        self._plain: dict[int, float] = {}  # such windows that are worked in behind others, and when last
        self._minimized: dict[int, bool] = {}  # those of them that were minimized, and whether opening them maximizes them
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._helper = False
        self._acted, self._input = 0.0, 0  # when this program last did something to a window, the person's last input then
        self._locked = 0.0  # until when no program may bring itself to the front
        self._solid = False
        self.unfocused: dict[int, float] = {}  # when one of these windows last lost its focus
        self._active: dict[int, float] = {}  # windows that are worked in, and when last
        self._pids: set[int] = set()  # the programs whose windows these are
        self._worked: dict[int, float] = {}  # the same, and until when: also after their windows were closed
        self._in_work: set[int] = set()  # menus and dialogs that are being put away
        self._reached: set[int] = set()  # and those that have to be on top for a moment
        self._hooks: dict[int, int] = {}  # programs whose new windows are reported before they are shown
        self._report = _EVENT(self._appeared)
        self._wake = False  # another window has just come to the front
        self._front = 0  # the window the person was last seen working in
        self._theirs, self._there = 0, 0.0  # the same without the taskbar and the desktop, and when it was last open
        self._switched = self._pressed = 0.0  # when Alt or the Windows key was last down, and a mouse button
        self.borrowed = False  # one of these windows has the focus on purpose
        atexit.register(self.show_all)
        with contextlib.suppress(Exception):
            tidy()

    def __contains__(self, hwnd: int) -> bool:
        return hwnd in self._all

    def acted(self) -> None:
        """A program may bring itself to the front now; that is not the person opening it."""
        self._acted, self._input = time.time(), winapi.person_input()

    def takes_mouse(self, hwnd: int) -> bool:
        """Not so a tooltip or a shadow: a click goes through it."""
        ex = self._all[hwnd]["ex"] if hwnd in self._all else _u.GetWindowLongW(hwnd, -20)
        return not ex & CLICK_THROUGH and winapi._class(hwnd) not in ("tooltips_class32", "SysShadow")

    def is_ours(self, hwnd: int) -> bool:
        """Is this a window that is worked in out of the person's sight, or a menu or a dialog of one?"""
        return hwnd in self._all or hwnd in self._plain or self.owns(hwnd)

    @property
    def persons(self) -> int:
        """The window the person was last seen working in."""
        return self._front

    def _note_front(self, new: int) -> None:
        """Remember the person's window."""
        fg = winapi.top_level(winapi.foreground())
        if fg and fg != new and not self.borrowed and not self.is_ours(fg):
            self._front = fg

    # ------------------------------------------------------------ hide and show

    def hide(self, hwnd: int, veil: bool = False, minimize: bool = False) -> bool:
        """Make a window work unseen (a minimized one is opened for it). False if the window
        does not allow it: then nothing has changed. With veil, a window that allows it no
        other way is cut away: then it cannot be read either. With minimize it ends up
        minimized, as the person did not have it open."""
        with self._lock:
            was = self._all.get(hwnd)
            if hwnd in self._refused or winapi.user32.IsHungAppWindow(hwnd):
                return was is not None
            if was is not None:
                was["used"] = time.time()
                if "veiled" in was:
                    return True
                if _u.IsIconic(hwnd):  # "show desktop" minimizes it again
                    self._open(hwnd)
                self._on_top(hwnd)
                return True
            ex = _u.GetWindowLongW(hwnd, -20)
            if ex & LAYERED and _elsewhere(hwnd):
                return True  # the other program puts it right
            key, alpha, flags = wintypes.DWORD(), wintypes.BYTE(255), wintypes.DWORD()
            if ex & LAYERED and not _u.GetLayeredWindowAttributes(hwnd, ctypes.byref(key), ctypes.byref(alpha), ctypes.byref(flags)):
                # It draws its own transparency. A shadow or a start-up picture is cut away
                # altogether; from anything else the model may still have to read.
                if not (veil or winapi.is_frame(hwnd)):
                    self._refused.add(hwnd)
                    return False
                if not self._keep(hwnd, {"pid": winapi.window_pid(hwnd), "ex": ex, "veiled": True, "minimized": False,
                                         "maximized": False, "used": time.time()}):
                    return False
                _cut(hwnd, True)
                return True
            iconic = bool(_u.IsIconic(hwnd))
            self._note_front(hwnd)
            was = {"pid": winapi.window_pid(hwnd), "ex": ex, "key": key.value, "alpha": alpha.value & 0xFF, "flags": flags.value,
                   "minimized": iconic or minimize, "maximized": _was_maximized(hwnd),
                   "covered": not (iconic or minimize or veil) and winapi.fully_covered(hwnd), "used": time.time()}
            if not self._keep(hwnd, was):  # first of all: from here on it must be put right again
                return False
            _set_ex(hwnd, ex | LAYERED | (0 if self._solid else CLICK_THROUGH))
            if not _u.GetWindowLongW(hwnd, -20) & LAYERED or \
                    not _u.SetLayeredWindowAttributes(hwnd, 0, 1 if self._solid else 0, ALPHA):  # WPF programs refuse it
                _set_ex(hwnd, ex)
                self._refused.add(hwnd)
                del self._all[hwnd]
                _write(self._all)
                return False
            if iconic:
                self._open(hwnd)
            else:
                self._look_after()
            self._on_top(hwnd)
        self._help()
        return True

    def _keep(self, hwnd: int, was: dict) -> bool:
        """Note how a window was. Without the list on the disk nobody could put it right after a crash."""
        self._all[hwnd] = was
        try:
            _write(self._all)
            return True
        except OSError:
            del self._all[hwnd]
            return False

    def used(self, hwnd: int) -> None:
        """This window is worked in, so it may have the focus within its program."""
        with self._lock:
            self._active[hwnd] = time.time()
            self._look_after()

    def stay_behind(self, hwnd: int) -> None:
        """A window that does not allow it (WPF programs) is worked in behind the person's one.
        It stays as it is, but its menus, lists and dialogs must not come up over theirs."""
        with self._lock:
            self._note_front(hwnd)
            if _u.IsIconic(hwnd):
                self._minimized[hwnd] = _was_maximized(hwnd)
            self._plain[hwnd] = time.time()
            self._pids = self._pids | set(winapi.programs(hwnd))
        self._look_after()
        end = time.time() + 0.2
        while winapi.window_pid(hwnd) not in self._hooks and time.time() < end:
            time.sleep(0.004)

    def _leave(self, hwnd: int) -> None:
        """Done with a window that stayed behind."""
        self._plain.pop(hwnd, None)
        maximized = self._minimized.pop(hwnd, None)
        if maximized is not None and _u.IsWindowVisible(hwnd) and not _u.IsIconic(hwnd) \
                and winapi.top_level(winapi.foreground()) != hwnd:
            _minimize(hwnd, maximized)

    def _look_after(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._watch, name="gcu-unseen", daemon=True)
            self._thread.start()

    def _open(self, hwnd: int) -> None:
        """Open a minimized window. Some programs come to the front then."""
        self.keep_front(1)
        _u.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE

    def keep_front(self, seconds: float) -> None:
        """Let no program bring itself to the front now, until the person does something."""
        self.acted()
        winapi.lock_front(True, "unseen")
        self._locked = time.time() + seconds
        self._look_after()

    def _on_top(self, hwnd: int) -> None:
        """Topmost: nothing covers it then, so a browser goes on drawing. Other programs do not
        care; their windows go behind the others, and with them the dialogs that cannot be
        made invisible."""
        if not winapi._class(hwnd).startswith(("WindowsForms10.", "TkTopLevel")) and not winapi.shows_page(hwnd):
            if not _u.GetWindowLongW(hwnd, -20) & TOPMOST and not _u.GetWindow(hwnd, 4) and hwnd != self._front:
                _place(hwnd, 1)
            return
        for _ in range(4):
            _place(hwnd, -1)
            if _u.GetWindowLongW(hwnd, -20) & TOPMOST:
                break
            _place(hwnd, -2)  # Windows ignores the first request now and then
        winapi.nudge(hwnd)

    def _behind(self, hwnd: int) -> None:
        """A dialog or a menu of an unseen window that must stay visible: not over the person's
        window."""
        if self._front and hwnd != self._front and _u.IsWindow(self._front) and not self.borrowed and hwnd not in self._reached:
            for h in winapi.windows_in_order(0) if _u.IsWindowVisible(hwnd) else ():
                if h == self._front:
                    return  # it is behind already
                if h == hwnd:
                    break
            menu = _u.GetWindowLongW(hwnd, -16) & 0x00C00000 != 0x00C00000  # WS_CAPTION
            host = self._host(hwnd) if menu else 0
            place = _over(host) or self._front if host in self._plain else 1 if menu else self._front
            _place(hwnd, place, at_once=True)  # it is not topmost any more then

    def show(self, hwnd: int) -> None:
        """Make it a normal window again, behind the others unless it is the active one."""
        with self._lock:
            was = self._all.pop(hwnd, None)
            if was is not None:
                _put_right(hwnd, was)
                _write(self._all)

    def show_all(self) -> None:
        for hwnd in list(self._active):
            with contextlib.suppress(Exception):
                self._active.pop(hwnd, None)
                _release(hwnd)
        for hwnd in list(self._all):
            with contextlib.suppress(Exception):
                self.show(hwnd)
        for hwnd in list(self._plain):
            self._leave(hwnd)
        self._unlock()

    @contextlib.contextmanager
    def solid(self):
        """Let the real mouse reach these windows for a moment. They still cannot be seen."""
        end = time.time() + 1
        while not self._solid and self._all and winapi.person_idle() < 0.15 and time.time() < end:
            time.sleep(0.01)  # the person's own click must not land on them
        with self._lock:
            outer, self._solid = self._solid, True
            for hwnd in [h for h, w in self._all.items() if "veiled" not in w]:
                _u.SetLayeredWindowAttributes(hwnd, 0, 1, ALPHA)
                _set_ex(hwnd, _u.GetWindowLongW(hwnd, -20) & ~CLICK_THROUGH)
        try:
            yield
        finally:
            with self._lock:
                self._solid = outer
                if not outer:
                    for hwnd in [h for h, w in self._all.items() if "veiled" not in w]:
                        _set_ex(hwnd, _u.GetWindowLongW(hwnd, -20) | CLICK_THROUGH)
                        _u.SetLayeredWindowAttributes(hwnd, 0, 0, ALPHA)

    @contextlib.contextmanager
    def within_reach(self, hwnd: int, x: int, y: int):
        """Programs ask Windows what is at the place of a click. So a menu or a list that is kept
        behind the person's window comes to the top for it, cut down to this one pixel."""
        if winapi.window_at(x, y) == hwnd:
            yield
            return
        self._reached.add(hwnd)
        try:
            _cut(hwnd, True, (x, y))
            for _ in range(5):
                _place(hwnd, -1, at_once=True)
                time.sleep(0.002)
                if winapi.window_at(x, y) == hwnd:
                    break
            yield
        finally:
            self._reached.discard(hwnd)
            if _u.IsWindow(hwnd):
                self._behind(hwnd)
                _cut(hwnd, False)

    # ------------------------------------------------------------ watching

    def owns(self, hwnd: int) -> bool:
        """Does this window (a menu, a drop-down list, a dialog) belong to an unseen one?"""
        for _ in range(8):
            hwnd = winapi.owner(hwnd)
            if not hwnd:
                return False
            if hwnd in self._all or hwnd in self._plain:
                return True
        return False

    def _host(self, hwnd: int) -> int:
        """The window that a menu or a list belongs to. Those of WPF programs do not say it; if the
        person is in a window of the same thread, it may be theirs (0)."""
        thread = lambda h: _u.GetWindowThreadProcessId(wintypes.HWND(h), None)
        if winapi.owner(hwnd) or not self._plain or thread(winapi.foreground()) == thread(hwnd):
            return winapi.owner(hwnd)
        return max((h for h in list(self._plain) if thread(h) == thread(hwnd)), key=self._plain.get, default=0)

    def _belonging(self) -> list[int]:
        """The menus and dialogs of unseen windows that can still be seen."""
        work = set(self._all) | set(self._plain)
        found = [h for h in winapi.windows_in_order(0) if h not in work and self.owns(h)]
        return found + [h for w in work if not winapi.owner(w) for h in winapi.attached(w) if h not in work and h not in found]

    def _tuck_away(self) -> None:
        for h in self._belonging():
            if h in self._refused:
                self._behind(h)
            else:
                self._put_away(h)

    def _put_away(self, hwnd: int) -> None:
        """A menu or a dialog of an unseen window: out of the person's way first, that works at
        once, then invisible if it allows that. On a thread of its own, as this may have to
        wait for a busy program."""
        def job():
            try:
                self._behind(hwnd)
                host = winapi.owner(hwnd)
                if self.hide(hwnd) and host in self._all and not _u.GetWindowLongW(host, -20) & TOPMOST:
                    self._on_top(host)  # Windows has put it behind the others together with its menu
            except Exception as ex:  # noqa: BLE001
                self.log("UNSEEN error: %r" % ex)
            finally:
                self._in_work.discard(hwnd)

        if hwnd not in self._in_work:
            self._in_work.add(hwnd)
            threading.Thread(target=job, name="gcu-put-away", daemon=True).start()

    def next_window(self) -> int:
        """The window the person goes on with when they have put one away: their next one, or else
        the desktop."""
        return next((w.hwnd for w in winapi.list_windows() if not w.minimized and not self.is_ours(w.hwnd)), 0) \
            or _u.FindWindowW("Progman", None)

    def _opened_by_person(self, hwnd: int) -> bool:
        """Did the person bring the window that is active now to the front?"""
        if winapi.person_idle() > 1.5:
            return False
        if time.time() - self._switched < 0.6:  # Alt+Tab, Win+Tab, Win+1
            return True
        under = winapi.window_at(*winapi.cursor_pos())
        if winapi._class(under) in ("Shell_TrayWnd", "Shell_SecondaryTrayWnd", "TaskListThumbnailWnd", "XamlExplorerHostIslandWindow"):
            return True
        if under == hwnd and time.time() - self._pressed < 1:  # they can see it and clicked on it
            return True
        if winapi._class(hwnd).startswith("Chrome_WidgetWin_") and self._theirs and winapi.window_pid(self._theirs) != winapi.window_pid(hwnd):
            return True  # a link they clicked in another program: a browser cannot come forward by itself then
        return time.time() - self._acted > 1

    def _left(self, hwnd: int, now: int) -> None:
        """The person has gone from a window of a browser to another program. A link there opens in the window
        that the browser was told last is the active one. If the model works in the same browser, that is
        the model's: tell theirs once more."""
        thread = lambda h: _u.GetWindowThreadProcessId(wintypes.HWND(h), None)
        if winapi._class(hwnd).startswith("Chrome_WidgetWin_") and _u.IsWindowVisible(hwnd) and not _u.IsIconic(hwnd) \
                and thread(now) != thread(hwnd) and any(h != hwnd and thread(h) == thread(hwnd) for h in list(self._active)):
            with held_back(hwnd):
                winapi.tell_active(hwnd)
                winapi.tell_active(hwnd, False)

    def _intrudes(self, hwnd: int) -> bool:
        """Did another window of such a program come to the front after an action, while the person
        did nothing? WPS Office does that when a document is closed."""
        return hwnd != self._front and self._worked.get(winapi.window_pid(hwnd), 0) > self._acted \
            and time.time() - self._acted < 3 and winapi.person_input() == self._input

    def _unlock(self) -> None:
        if self._locked:
            self._locked = 0.0
            winapi.lock_front(False, "unseen")

    def _appeared(self, _hook, event, hwnd, thing, child, _thread, _time) -> None:
        """Windows reports that a window has just been shown, that it was created, or that it has
        come to the front."""
        if event == 0x3:
            self._wake = True
            if hwnd in self._all:  # it is sent back at once, and its page loses the focus with that
                self.unfocused[hwnd] = time.time()
        elif hwnd and not thing and not child and (self._all or self._plain) and hwnd not in self._all \
                and hwnd not in self._plain and winapi.top_level(hwnd) == hwnd:
            with contextlib.suppress(Exception):
                if event == 0x8000:
                    if _u.GetWindowLongW(hwnd, -20) & 0x08000000 and self._host(hwnd) in self._plain:  # WS_EX_NOACTIVATE
                        self._behind(hwnd)
                elif self.owns(hwnd) or winapi.window_pid(hwnd) in self._pids and hwnd in self._belonging():
                    self._put_away(hwnd)  # a browser shows its file dialogs from another process

    def _listen(self) -> None:
        """The menus and lists of WPF programs cannot be made invisible. To have them behind the
        person's window before they are shown, one has to know as soon as they are created."""
        pids = {winapi.window_pid(h) for h in list(self._plain)}
        for pid in set(self._hooks) - pids:
            _u.UnhookWinEvent(self._hooks.pop(pid))
        for pid in pids - set(self._hooks):
            self._hooks[pid] = _u.SetWinEventHook(0x8000, 0x8000, None, self._report, pid, 0, 0x2)  # EVENT_OBJECT_CREATE

    def _watch(self) -> None:
        hooks = [_u.SetWinEventHook(e, e, None, self._report, 0, 0, 0x2)  # not our own windows
                 for e in (0x8002, 0x3)]  # EVENT_OBJECT_SHOW, EVENT_SYSTEM_FOREGROUND
        try:
            self._watching()
        finally:
            for h in [*hooks, *self._hooks.values()]:
                _u.UnhookWinEvent(h)
            self._hooks.clear()

    def _watching(self) -> None:
        looked, tries, mute, msg = 0.0, 0, 0, wintypes.MSG()
        while self._all or self._plain or self._active or self._locked or time.time() - self._acted < 3:
            wait = time.time() + (0.004 if time.time() - self._acted < 1 else 0.03)
            while (left := wait - time.time()) > 0 and not self._wake:
                _u.MsgWaitForMultipleObjects(0, None, False, max(1, int(left * 1000)), 0x04FF)  # QS_ALLINPUT
                while _u.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):  # this calls _appeared
                    _u.DispatchMessageW(ctypes.byref(msg))
            self._wake = False
            try:
                if time.time() > self._locked or winapi.person_input() != self._input:
                    self._unlock()
                if any(winapi.user32.GetAsyncKeyState(k) & 0x8000 for k in (0x12, 0x5B, 0x5C)):
                    self._switched = time.time()
                if not self.borrowed and any(winapi.user32.GetAsyncKeyState(k) & 0x8000 for k in (0x01, 0x02)):
                    self._pressed = time.time()
                self._listen()
                there = _u.IsWindowVisible(self._theirs) and not _u.IsIconic(self._theirs)
                if there:
                    self._there = time.time()
                put_away = self._theirs and not there and time.time() - self._there < 0.5  # closed or minimized just now
                fg = winapi.top_level(winapi.foreground())
                if not self.is_ours(fg) and not self._intrudes(fg):
                    self._front, tries = fg or self._front, 0
                    if fg and winapi._class(fg) not in ("Shell_TrayWnd", "Shell_SecondaryTrayWnd", "Progman", "WorkerW"):
                        was, self._theirs = self._theirs, fg
                        if was and was != fg:
                            self._left(was, fg)
                    mute = mute + 1 if fg and not self.borrowed and not self._solid and winapi.takes_no_keys(fg) else 0
                    if fg == self._theirs and put_away:
                        winapi.hand_back(self.next_window())  # it was handed back while they were minimizing it
                    elif 3 <= mute < 30 and mute % 3 == 0:
                        winapi.hand_back(fg)
                elif self.borrowed or self._solid:
                    pass
                elif put_away:  # Windows took this one for their next window
                    self._front = self.next_window()
                    winapi.hand_back(self._front)
                elif self._opened_by_person(fg):
                    pid = winapi.window_pid(fg)
                    if fg in self._plain:
                        self._front = fg
                        self._plain.pop(fg)
                        self._minimized.pop(fg, None)
                    for h in [h for h, w in list(self._all.items()) if w["pid"] == pid]:
                        self.show(h)
                elif self._front and _u.IsWindow(self._front):  # it came forward by itself
                    tries += 1
                    winapi.hand_back(self._front) if tries % 20 else winapi.focus_window(self._front)
                now = time.time()
                if now - looked < (0.03 if now - self._acted < 3 else 0.25):
                    continue
                looked = now
                for h, used in list(self._active.items()):
                    if now - used > KEEP:
                        del self._active[h]
                        _release(h)
                        self.unfocused[h] = now
                for h, used in list(self._plain.items()):
                    if not _u.IsWindow(h) or now - used > KEEP:
                        self._leave(h)
                self._pids = {p for h in [*self._all, *self._plain] for p in winapi.programs(h)}
                self._worked.update(dict.fromkeys(self._pids, now + 1))
                self._refused = {h for h in self._refused if _u.IsWindow(h)}
                for h, was in list(self._all.items()):
                    if not _u.IsWindow(h):
                        with self._lock:
                            self._all.pop(h, None)
                            _write(self._all)
                    elif now - was["used"] > KEEP and h not in self._active and now - self.unfocused.get(h, 0) > 0.5 and not self.owns(h):
                        self.show(h)
                    elif was.get("covered") and not self._solid and _bare(h):
                        # The person has put away what covered it: they expect to see it now. Not
                        # when they asked for the desktop itself (Win+D).
                        was["covered"] = False
                        if now - self._switched > 2:
                            self.show(h)
                self._tuck_away()
            except Exception as ex:  # noqa: BLE001
                self.log("UNSEEN error: %r" % ex)
                time.sleep(1)

    # ------------------------------------------------------------ the helper

    def _help(self) -> None:
        """Start the helper process, once. Through Explorer: what ends this program together
        with everything it started must not end the helper too."""
        if self._helper:
            return
        self._helper = True
        exe = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
        threading.Thread(target=start_by_explorer, name="gcu-helper", daemon=True, args=(
            exe if os.path.exists(exe) else sys.executable, "-m gcu.unseen %d" % os.getpid(), ROOT)).start()


def start_by_explorer(exe: str, arguments: str = "", folder: str = "") -> None:
    """Start a program as if from the Start menu: it does not depend on this one."""
    def job():
        import comtypes
        from comtypes.client import CreateObject

        comtypes.CoInitializeEx(comtypes.COINIT_APARTMENTTHREADED)
        shortcut = CreateObject("WScript.Shell", dynamic=True).CreateShortcut(link)
        shortcut.TargetPath, shortcut.Arguments, shortcut.WorkingDirectory = exe, arguments, folder
        shortcut.Save()
        subprocess.Popen(["explorer.exe", link])

    for old in glob.glob(os.path.join(tempfile.gettempdir(), "gcu-start-*.lnk")):
        with contextlib.suppress(OSError):
            if time.time() - os.path.getmtime(old) > 60:
                os.remove(old)
    link = os.path.join(tempfile.gettempdir(), "gcu-start-%d.lnk" % time.time_ns())
    t = threading.Thread(target=job, name="gcu-start", daemon=True)
    t.start()
    t.join(10)


def main() -> None:
    """Wait for a program to end, then put right the windows it left unseen."""
    h = winapi.kernel32.OpenProcess(0x00100000, False, int(sys.argv[1]))  # SYNCHRONIZE
    if h:
        winapi.kernel32.WaitForSingleObject(h, 0xFFFFFFFF)
    time.sleep(0.3)
    tidy()


if __name__ == "__main__":
    main()
