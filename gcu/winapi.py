"""Low-level Windows helpers: DPI awareness, windows, mouse and keyboard input.

All coordinates are physical screen pixels. The process is made
Per-Monitor-V2 DPI aware on import, so window rectangles, UI Automation
rectangles, screenshots and the cursor all use the same pixel grid.
"""

from __future__ import annotations

import ctypes
import os
import threading
import time
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi")

# Per-Monitor-V2 DPI awareness. Must run before any window or UIA call.
try:
    user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:  # older Windows
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        user32.SetProcessDPIAware()

ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0002, 0x0004
MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP = 0x0008, 0x0010
MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP = 0x0020, 0x0040
MOUSEEVENTF_WHEEL, MOUSEEVENTF_HWHEEL = 0x0800, 0x1000
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP, KEYEVENTF_UNICODE = 0x0001, 0x0002, 0x0004

user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
user32.SendInput.restype = wintypes.UINT
user32.WindowFromPoint.argtypes = (wintypes.POINT,)
user32.WindowFromPoint.restype = wintypes.HWND
user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
user32.GetAncestor.restype = wintypes.HWND
user32.GetForegroundWindow.restype = wintypes.HWND


def _send(inputs: list[INPUT]) -> None:
    if not inputs:
        return
    arr = (INPUT * len(inputs))(*inputs)
    watch_person()
    sent = user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))
    _own_input()
    if sent != len(inputs):
        raise OSError(
            "Windows blocked the simulated input (SendInput sent %d of %d). "
            "The target window may belong to a program running as administrator." % (sent, len(inputs))
        )


def _mouse(flags: int, data: int = 0) -> INPUT:
    i = INPUT(type=INPUT_MOUSE)
    i.mi = MOUSEINPUT(0, 0, ctypes.c_uint32(data & 0xFFFFFFFF).value, flags, 0, 0)
    return i


def _key(vk: int = 0, scan: int = 0, flags: int = 0) -> INPUT:
    i = INPUT(type=INPUT_KEYBOARD)
    i.ki = KEYBDINPUT(vk, scan, flags, 0, 0)
    return i


# ---------------------------------------------------------------- screen

def virtual_screen() -> tuple[int, int, int, int]:
    """(left, top, width, height) of the whole desktop across monitors."""
    g = user32.GetSystemMetrics
    return g(76), g(77), g(78), g(79)


def primary_size() -> tuple[int, int]:
    return user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)


def cursor_pos() -> tuple[int, int]:
    p = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


user32.OpenInputDesktop.restype = wintypes.HANDLE
user32.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
user32.GetUserObjectInformationW.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                             wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
user32.CloseDesktop.argtypes = [wintypes.HANDLE]


def secure_desktop() -> bool:
    """True while Windows shows its secure desktop: a UAC admin prompt, the lock screen or
    the Ctrl+Alt+Del screen. Programs can't see, click or type there (only the person can),
    and GetCursorPos fails, which reads as the cursor sitting at (0,0)."""
    h = user32.OpenInputDesktop(0, False, 0x0001)  # DESKTOP_READOBJECTS
    if not h:
        return True  # the secure desktop can't be opened from here
    try:
        buf = ctypes.create_unicode_buffer(64)
        n = wintypes.DWORD()
        if not user32.GetUserObjectInformationW(h, 2, buf, ctypes.sizeof(buf), ctypes.byref(n)):  # UOI_NAME
            return False
        return buf.value.lower() != "default"
    finally:
        user32.CloseDesktop(h)


# ---------------------------------------------------------------- mouse

def move(x: int, y: int) -> None:
    watch_person()
    moved = user32.SetCursorPos(int(x), int(y))
    _own_input()
    if not moved:
        raise OSError("Could not move the mouse to (%d, %d)" % (x, y))


_BUTTONS = {
    "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
    "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
    "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
}


def click(x: int, y: int, button: str = "left", clicks: int = 1) -> None:
    down, up = _BUTTONS[button]
    move(x, y)
    time.sleep(0.05)
    for n in range(max(1, clicks)):
        _send([_mouse(down), _mouse(up)])
        if n + 1 < clicks:
            time.sleep(0.06)


def drag(x1: int, y1: int, x2: int, y2: int, button: str = "left") -> None:
    down, up = _BUTTONS[button]
    move(x1, y1)
    time.sleep(0.08)
    _send([_mouse(down)])
    time.sleep(0.08)
    steps = 16
    for i in range(1, steps + 1):
        move(round(x1 + (x2 - x1) * i / steps), round(y1 + (y2 - y1) * i / steps))
        time.sleep(0.015)
    for i in range(6):  # what is dropped into needs a moment to notice it, and the mouse moving
        move(x2 - i % 2, y2)
        time.sleep(0.05)
    move(x2, y2)
    _send([_mouse(up)])


def scroll(x: int, y: int, direction: str, amount: int) -> None:
    move(x, y)
    time.sleep(0.05)
    amount = max(1, min(int(amount), 50))
    if direction in ("up", "down"):
        delta = 120 if direction == "up" else -120
        flags = MOUSEEVENTF_WHEEL
    else:
        delta = 120 if direction == "right" else -120
        flags = MOUSEEVENTF_HWHEEL
    for _ in range(amount):
        _send([_mouse(flags, delta)])
        time.sleep(0.02)


# ---------------------------------------------------------------- keyboard

VK = {
    "backspace": 0x08, "tab": 0x09, "enter": 0x0D, "return": 0x0D, "shift": 0x10, "ctrl": 0x11,
    "control": 0x11, "alt": 0x12, "pause": 0x13, "capslock": 0x14, "esc": 0x1B, "escape": 0x1B,
    "space": 0x20, "pageup": 0x21, "pgup": 0x21, "pagedown": 0x22, "pgdn": 0x22, "end": 0x23,
    "home": 0x24, "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28, "printscreen": 0x2C,
    "insert": 0x2D, "delete": 0x2E, "del": 0x2E, "win": 0x5B, "windows": 0x5B, "lwin": 0x5B,
    "rwin": 0x5C, "apps": 0x5D, "menu": 0x5D, "numlock": 0x90, "scrolllock": 0x91,
    "plus": 0xBB, "comma": 0xBC, "minus": 0xBD, "period": 0xBE,
    ";": 0xBA, "=": 0xBB, ",": 0xBC, "-": 0xBD, ".": 0xBE, "/": 0xBF, "`": 0xC0,
    "[": 0xDB, "\\": 0xDC, "]": 0xDD, "'": 0xDE,
}
for _i in range(1, 25):
    VK["f%d" % _i] = 0x6F + _i
for _c in "abcdefghijklmnopqrstuvwxyz":
    VK[_c] = ord(_c.upper())
for _c in "0123456789":
    VK[_c] = ord(_c)

_EXTENDED = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2C, 0x2D, 0x2E, 0x5B, 0x5C, 0x5D, 0x90}
_MODIFIERS = {0x10, 0x11, 0x12, 0x5B, 0x5C}


def parse_combo(combo: str) -> list[int]:
    parts = [p.strip().lower() for p in combo.replace(" ", "").split("+")]
    if combo.strip().endswith("++"):
        parts = [p for p in parts if p] + ["plus"]
    vks = []
    for p in parts:
        if not p:
            continue
        if p not in VK:
            raise ValueError("Unknown key name %r in %r" % (p, combo))
        vks.append(VK[p])
    if not vks:
        raise ValueError("No keys given")
    return vks


def press_combo(combo: str) -> None:
    """Press a key combination such as 'ctrl+s', 'alt+f4', 'enter'."""
    vks = parse_combo(combo)
    downs, ups = [], []
    for vk in vks:
        f = KEYEVENTF_EXTENDEDKEY if vk in _EXTENDED else 0
        downs.append(_key(vk, 0, f))
        ups.insert(0, _key(vk, 0, f | KEYEVENTF_KEYUP))
    _send(downs)
    time.sleep(0.03)
    _send(ups)


def release_modifiers() -> None:
    """Release modifier keys that are reported as held down."""
    ups = []
    for vk in (0x10, 0x11, 0x12, 0x5B, 0x5C, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5):
        if user32.GetAsyncKeyState(vk) & 0x8000:
            ups.append(_key(vk, 0, KEYEVENTF_KEYUP))
    _send(ups)


def type_unicode(text: str) -> None:
    """Type text as Unicode key events (works for Chinese without the IME)."""
    batch: list[INPUT] = []
    for ch in text:
        if ch == "\r":
            continue
        if ch == "\n":
            batch += [_key(0x0D), _key(0x0D, 0, KEYEVENTF_KEYUP)]
            continue
        if ch == "\t":
            batch += [_key(0x09), _key(0x09, 0, KEYEVENTF_KEYUP)]
            continue
        data = ch.encode("utf-16-le")
        for k in range(0, len(data), 2):
            unit = data[k] | (data[k + 1] << 8)
            batch += [_key(0, unit, KEYEVENTF_UNICODE), _key(0, unit, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)]
        if len(batch) >= 64:
            _send(batch)
            batch = []
            time.sleep(0.01)
    _send(batch)


def paste_text(text: str) -> None:
    """Paste text with Ctrl+V. The person's clipboard is put back afterwards."""
    from . import clipboard

    with clipboard.borrowed([(clipboard.TEXT, clipboard.lines(text))]):
        time.sleep(0.05)
        press_combo("ctrl+v")
        time.sleep(0.25)


# ---------------------------------------------------------------- windows

class WindowInfo:
    __slots__ = ("hwnd", "title", "cls", "pid", "exe", "rect", "minimized")

    def __init__(self, hwnd, title, cls, pid, exe, rect, minimized):
        self.hwnd, self.title, self.cls, self.pid = hwnd, title, cls, pid
        self.exe, self.rect, self.minimized = exe, rect, minimized


def _title(hwnd) -> str:
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


WPF = "HwndWrapper["  # the class of all windows of WPF programs begins like this


def _class(hwnd) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def window_pid(hwnd) -> int:
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def process_name(pid: int) -> str:
    name = ""
    h = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if h:
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(1024)
            if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                name = os.path.basename(buf.value)
        finally:
            kernel32.CloseHandle(h)
    return name


def process_started(pid: int) -> float:
    """When a process was started (seconds since 1970; 0 if unknown)."""
    h = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return 0.0
    try:
        t = [wintypes.FILETIME() for _ in range(4)]
        if not kernel32.GetProcessTimes(h, *(ctypes.byref(x) for x in t)):
            return 0.0
        return ((t[0].dwHighDateTime << 32) + t[0].dwLowDateTime) / 1e7 - 11644473600
    finally:
        kernel32.CloseHandle(h)


ADMIN = 0x3000  # the integrity level of programs that run as administrator (others: 0x2000 or less)
_advapi32 = ctypes.WinDLL("advapi32")
_advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
_advapi32.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                          ctypes.POINTER(wintypes.DWORD)]
_advapi32.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
_advapi32.GetSidSubAuthorityCount.argtypes = [ctypes.c_void_p]
_advapi32.GetSidSubAuthority.restype = ctypes.POINTER(wintypes.DWORD)
_advapi32.GetSidSubAuthority.argtypes = [ctypes.c_void_p, wintypes.DWORD]


def _level(pid: int) -> int:
    """The integrity level of a process, or 0 if it cannot be read."""
    h = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    token, size = wintypes.HANDLE(), wintypes.DWORD()
    try:
        if not h or not _advapi32.OpenProcessToken(h, 8, ctypes.byref(token)):  # TOKEN_QUERY
            return 0
        buf = ctypes.create_string_buffer(256)
        if not _advapi32.GetTokenInformation(token, 25, buf, 256, ctypes.byref(size)):  # TokenIntegrityLevel
            return 0
        sid = ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0]
        return _advapi32.GetSidSubAuthority(sid, _advapi32.GetSidSubAuthorityCount(sid)[0] - 1)[0]
    finally:
        for x in (token, h):
            if x:
                kernel32.CloseHandle(x)


def is_admins(hwnd) -> bool:
    """Does this window belong to a program that runs as administrator, and this program does not?
    Then Windows drops every click and key for it without a word, and does not show its controls."""
    return _level(window_pid(hwnd)) >= ADMIN > _level(kernel32.GetCurrentProcessId())


def command_line(pid: int) -> str:
    """The command line a process was started with ("" if it cannot be read)."""
    h = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        size = wintypes.ULONG(0)
        query = ctypes.windll.ntdll.NtQueryInformationProcess
        query.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.ULONG, ctypes.POINTER(wintypes.ULONG)]
        query(h, 60, None, 0, ctypes.byref(size))  # 60 = ProcessCommandLineInformation
        buf = ctypes.create_string_buffer(size.value or 2)
        if not size.value or query(h, 60, buf, size.value, ctypes.byref(size)):
            return ""
        length = ctypes.c_ushort.from_buffer(buf, 0).value  # a UNICODE_STRING, its text right behind it
        start = ctypes.sizeof(ctypes.c_void_p) * 2
        return buf.raw[start:start + length].decode("utf-16-le", "replace")
    finally:
        kernel32.CloseHandle(h)


def show_behind(hwnd) -> None:
    """Open a minimized window without focus, behind all others."""
    flags = 0x0001 | 0x0002 | 0x0010  # NOSIZE, NOMOVE, NOACTIVATE
    user32.SetWindowPos(wintypes.HWND(hwnd), wintypes.HWND(1), 0, 0, 0, 0, flags)
    user32.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE
    user32.SetWindowPos(wintypes.HWND(hwnd), wintypes.HWND(1), 0, 0, 0, 0, flags)


def window_rect(hwnd) -> tuple[int, int, int, int]:
    r = wintypes.RECT()
    # DWMWA_EXTENDED_FRAME_BOUNDS: the visible frame, without the invisible resize border.
    if dwmapi.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(r), ctypes.sizeof(r)) != 0:
        user32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


def in_client_area(hwnd, x: int, y: int) -> bool:
    """Is this screen point inside the window's content, not on its title bar, frame or scroll bar?"""
    r, p = wintypes.RECT(), wintypes.POINT(x, y)
    user32.GetClientRect(wintypes.HWND(hwnd), ctypes.byref(r))
    user32.ScreenToClient(wintypes.HWND(hwnd), ctypes.byref(p))
    return 0 <= p.x < r.right and 0 <= p.y < r.bottom


def _cloaked(hwnd) -> bool:
    v = wintypes.DWORD()
    if dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(v), ctypes.sizeof(v)) == 0:
        return v.value != 0
    return False


def window_info(hwnd) -> WindowInfo:
    pid = window_pid(hwnd)
    return WindowInfo(
        hwnd, _title(hwnd), _class(hwnd), pid, process_name(pid), window_rect(hwnd), bool(user32.IsIconic(hwnd))
    )


_SKIP_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd", "Windows.UI.Core.CoreWindow"}


def list_windows() -> list[WindowInfo]:
    """Visible top-level application windows, front to back (z-order)."""
    out: list[WindowInfo] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _):
        if not user32.IsWindowVisible(hwnd) or _cloaked(hwnd):
            return True
        title = _title(hwnd)
        if not title:
            return True
        ex = user32.GetWindowLongW(hwnd, -20)
        if ex & 0x00000080 and not ex & 0x00040000:  # tool window
            return True
        cls = _class(hwnd)
        if cls in _SKIP_CLASSES:
            return True
        info = window_info(hwnd)
        l, t, r, b = info.rect
        if not info.minimized and (r - l < 40 or b - t < 30):
            return True
        out.append(info)
        return True

    user32.EnumWindows(cb, 0)
    return out


def all_windows(exe: str, cls: str) -> list[int]:
    """The windows of a program of one class, also those that it has not shown yet."""
    out: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _):
        if _class(hwnd) == cls and process_name(window_pid(hwnd)).lower() == exe:
            out.append(hwnd)
        return True

    user32.EnumWindows(cb, 0)
    return out


def foreground() -> int:
    return user32.GetForegroundWindow() or 0


def top_level(hwnd) -> int:
    return user32.GetAncestor(hwnd, 2) or hwnd  # GA_ROOT


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


_own_tick: int | None = None  # when this program last sent input
_person_tick: int | None = None  # when the person last did


def _input_tick() -> int:
    info = LASTINPUTINFO(ctypes.sizeof(LASTINPUTINFO), 0)
    return info.dwTime if user32.GetLastInputInfo(ctypes.byref(info)) else 0


def _own_input() -> None:
    global _own_tick
    _own_tick = kernel32.GetTickCount() & 0xFFFFFFFF


def watch_person() -> None:
    """Notice input that did not come from this program. Called before every input it sends."""
    global _person_tick
    t = _input_tick()
    if _own_tick is None or 100 < ((t - _own_tick) & 0xFFFFFFFF) < 0x80000000:
        _person_tick = t


def person_input() -> int:
    """When the person last used the mouse or the keyboard (a number that changes then)."""
    watch_person()
    return _person_tick or 0


def person_idle() -> float:
    """Seconds since the person at the computer last used the mouse or the keyboard."""
    watch_person()
    if _person_tick is None:
        return float("inf")
    return ((kernel32.GetTickCount() - _person_tick) & 0xFFFFFFFF) / 1000.0


def watching() -> bool:
    """Is somebody probably at the computer without touching it: does a program keep the display
    on (a video, a meeting) or fill the whole screen (a game, a presentation)?"""
    asked, state = wintypes.ULONG(), ctypes.c_int()
    if ctypes.windll.powrprof.CallNtPowerInformation(16, None, 0, ctypes.byref(asked), 4) == 0 and asked.value & 2:
        return True  # SystemExecutionState, ES_DISPLAY_REQUIRED
    return ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state)) == 0 and state.value in (2, 3, 4)


def visible_points(hwnd) -> list[tuple[int, int]]:
    """Points of a window that no other window hides (from a grid of 13 x 13)."""
    l, t, r, b = window_rect(hwnd)
    vx, vy, vw, vh = virtual_screen()
    l, t, r, b = max(l, vx), max(t, vy), min(r, vx + vw), min(b, vy + vh)
    pts = [(l + 2 + (r - l - 5) * i // 12, t + 2 + (b - t - 5) * j // 12) for i in range(13) for j in range(13)]
    return [(x, y) for x, y in pts if window_at(x, y) == hwnd]


def fully_covered(hwnd) -> bool:
    return not visible_points(hwnd)


def covering(hwnd, x: int, y: int) -> int:
    """The window of another program that lies above a window at this point, 0 if none does."""
    top = window_at(x, y)
    other = top and top != hwnd and window_pid(top) != window_pid(hwnd) and top not in popups(hwnd)
    return top if other else 0


def raise_quietly(hwnd) -> None:
    """Bring a window above the others without giving it the focus."""
    flags = 0x0001 | 0x0002 | 0x0010  # NOSIZE, NOMOVE, NOACTIVATE
    for after in (-1, -2):  # topmost, then not topmost any more: ends up above the rest
        user32.SetWindowPos(wintypes.HWND(hwnd), wintypes.HWND(after), 0, 0, 0, 0, flags)
    nudge(hwnd)


def nudge(hwnd) -> None:
    """Make a browser check whether its window is still covered. It does so after certain
    window events, and a change of the order of the windows is none of them: without this it
    would go on believing that nobody sees it, and draw nothing. So it is told that somebody
    has just finished moving the window."""
    user32.NotifyWinEvent(0x000B, wintypes.HWND(hwnd), 0, 0)  # EVENT_SYSTEM_MOVESIZEEND, OBJID_WINDOW


def windows_in_order(pid: int) -> list[int]:
    """All visible top-level windows of a program (0: of all), also untitled ones (menus,
    popups), front to back."""
    out: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _):
        if user32.IsWindowVisible(hwnd) and (not pid or window_pid(hwnd) == pid):
            out.append(hwnd)
        return True

    user32.EnumWindows(cb, 0)
    return out


def process_windows(pid: int) -> set[int]:
    return set(windows_in_order(pid))


def magnified(hwnd) -> float:
    """How much Windows enlarges the picture of a program that does not know about high
    resolution (1.0 = not at all)."""
    try:
        context = user32.GetWindowDpiAwarenessContext
        context.argtypes, context.restype = (wintypes.HWND,), ctypes.c_void_p
        awareness = user32.GetAwarenessFromDpiAwarenessContext
        awareness.argtypes = (ctypes.c_void_p,)
        if awareness(context(hwnd)) >= 2:  # it draws for each screen itself
            return 1.0
        monitor = user32.MonitorFromWindow
        monitor.argtypes, monitor.restype = (wintypes.HWND, wintypes.DWORD), wintypes.HANDLE
        x, y = wintypes.UINT(), wintypes.UINT()
        ctypes.windll.shcore.GetDpiForMonitor(wintypes.HANDLE(monitor(hwnd, 2)), 0, ctypes.byref(x), ctypes.byref(y))
        own = user32.GetDpiForWindow(wintypes.HWND(hwnd))
        return x.value / own if x.value and own else 1.0
    except (OSError, AttributeError):
        return 1.0


def own_transparency(hwnd) -> bool:
    """Does this window have see-through parts that it draws itself (rounded corners, a shadow)?"""
    if not user32.GetWindowLongW(hwnd, -20) & 0x80000:  # WS_EX_LAYERED
        return False
    key, alpha, flags = wintypes.DWORD(), wintypes.BYTE(), wintypes.DWORD()
    return not user32.GetLayeredWindowAttributes(wintypes.HWND(hwnd), ctypes.byref(key), ctypes.byref(alpha), ctypes.byref(flags))


def is_frame(hwnd) -> bool:
    """Is this only the drawn shadow around another window (WPS Office has such windows)?"""
    owner = user32.GetWindow(hwnd, 4)  # GW_OWNER
    if not owner or not user32.GetWindowLongW(hwnd, -20) & 0x80000 or user32.IsIconic(owner):  # WS_EX_LAYERED
        return False
    l, t, r, b = window_rect(hwnd)
    ol, ot, or_, ob = window_rect(owner)
    return l < ol and t < ot and r > or_ and b > ob


def owner(hwnd) -> int:
    """The window that a menu or a dialog belongs to, 0 if none. An owner that sits inside a
    window of another program stands for that window."""
    o = user32.GetWindow(hwnd, 4) or 0  # GW_OWNER
    return top_level(o) if o else 0


def programs(hwnd) -> set[int]:
    """The programs that draw a window."""
    return {window_pid(hwnd)} | {window_pid(h) for h in children(hwnd)}


def _threads_inside(hwnd) -> set[int]:
    """The threads of other programs that draw a part of this window. (WPS Office shows each
    document as a window of another program inside its own.)"""
    pid = window_pid(hwnd)
    return {user32.GetWindowThreadProcessId(h, None) for h in children(hwnd) if window_pid(h) != pid}


def attached(hwnd) -> list[int]:
    """The menus, drop-down lists and the like that a window has open, with the shadows around
    them, front to back."""
    thread, inside, out = user32.GetWindowThreadProcessId(hwnd, None), _threads_inside(hwnd), []
    theirs = top_level(foreground())
    if inside and theirs != hwnd:
        inside -= _threads_inside(theirs)  # the menu may be the person's, who has a document open as well
    for h in windows_in_order(0):
        t = user32.GetWindowThreadProcessId(h, None)
        if h == hwnd or t not in inside and window_pid(h) != window_pid(hwnd):
            continue
        if user32.GetWindowLongW(h, -16) & 0x00C00000 == 0x00C00000:  # WS_CAPTION: a window or a dialog
            continue
        root, n = h, 0
        while root != hwnd and n < 8 and owner(root):
            root, n = owner(root), n + 1
        # Classic menus, those of WinForms and those of a document in WPS Office have no owner.
        if root == hwnd or not _title(root) and (root == h and t == thread or t in inside):
            out.append(h)
    return out


def popups(hwnd) -> list[int]:
    """The menus, drop-down lists and the like that a window has open, front to back."""
    out = []
    for h in attached(hwnd):
        l, t, r, b = window_rect(h)
        if r - l >= 8 and b - t >= 8 and not is_frame(h):
            out.append(h)
    return out


def children(hwnd) -> list[int]:
    """All visible child windows, of every level."""
    out: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(h, _):
        if user32.IsWindowVisible(h):
            out.append(h)
        return True

    user32.EnumChildWindows(wintypes.HWND(hwnd), cb, 0)
    return out


def active_in(hwnd) -> int:
    """The window that is the active one of this window's thread, also while another program is in front."""
    info = GUITHREADINFO(cbSize=ctypes.sizeof(GUITHREADINFO))
    thread = user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), None)
    return (info.hwndActive or 0) if thread and user32.GetGUIThreadInfo(thread, ctypes.byref(info)) else 0


def tell_active(hwnd, active: bool = True) -> None:
    """Tell a window that it is the active one, or that it is not. For Windows, and for all other windows, nothing changes."""
    user32.SendMessageTimeoutW(wintypes.HWND(hwnd), 0x0006, wintypes.WPARAM(active), wintypes.LPARAM(0), 2, 1000,  # WM_ACTIVATE
                               ctypes.byref(ctypes.c_size_t()))


def web_views(hwnd) -> list[int]:
    """The windows that take the input for web pages: a browser's own window or, in a program with a
    page in its window (WebView2 or CEF: the new Outlook, Teams), the one of that page."""
    if _class(hwnd).startswith("Chrome_WidgetWin"):
        return [hwnd]
    found = [h for h in children(hwnd) if _class(h).startswith("Chrome_WidgetWin")]
    return [h for h in found if not any(user32.IsChild(wintypes.HWND(h), wintypes.HWND(o)) for o in found)]


def shows_page(hwnd) -> bool:
    """Is this a browser, or a program with a web page in a good part of its window?"""
    size = lambda h: (lambda l, t, r, b: (r - l) * (b - t))(*window_rect(h))
    return any(h == hwnd or 4 * size(h) >= size(hwnd) for h in web_views(hwnd))


class GUITHREADINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD), ("hwndActive", wintypes.HWND),
                ("hwndFocus", wintypes.HWND), ("hwndCapture", wintypes.HWND), ("hwndMenuOwner", wintypes.HWND),
                ("hwndMoveSize", wintypes.HWND), ("hwndCaret", wintypes.HWND), ("rcCaret", wintypes.RECT)]


def captures(hwnd) -> int:
    """The window that gets all mouse input of this window's thread at the moment, 0 if none."""
    info = GUITHREADINFO(cbSize=ctypes.sizeof(GUITHREADINFO))
    thread = user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), None)
    return user32.GetGUIThreadInfo(thread, ctypes.byref(info)) and info.hwndCapture or 0


def focus_in(hwnd) -> int:
    """The window that has the keyboard focus within a window's program part (0 = none)."""
    info = GUITHREADINFO(cbSize=ctypes.sizeof(GUITHREADINFO))
    if not user32.GetGUIThreadInfo(user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), None), ctypes.byref(info)):
        return 0
    return info.hwndFocus or 0


def window_at(x: int, y: int) -> int:
    h = user32.WindowFromPoint(wintypes.POINT(int(x), int(y)))
    return top_level(h) if h else 0


def _click_title(hwnd) -> None:
    """Activate a window like a person does: with a click on its title bar."""
    l, t, r, b = window_rect(hwnd)
    lparam = lambda x, y: ((y & 0xFFFF) << 16) | (x & 0xFFFF)
    hit = ctypes.c_size_t()
    for y in range(t + 6, min(b, t + 46), 8):
        for x in range((l + r) // 2, r - 150, 40):
            if window_at(x, y) == hwnd and user32.SendMessageTimeoutW(
                    wintypes.HWND(hwnd), 0x0084, 0, wintypes.LPARAM(lparam(x, y)), 2, 300, ctypes.byref(hit)) \
                    and hit.value == 2:  # WM_NCHITTEST, HTCAPTION
                at = cursor_pos()
                click(x, y)
                time.sleep(0.1)
                move(*at)
                return


def _activate(hwnd, raise_it: bool = False) -> None:
    """Make a window the active one. Only the program in front may do that, so this thread joins
    it for a moment."""
    cur, fg = kernel32.GetCurrentThreadId(), foreground()
    thread = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    attached = bool(thread and thread != cur and user32.AttachThreadInput(cur, thread, True))
    try:
        if raise_it:
            user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    finally:
        if attached:
            user32.AttachThreadInput(cur, thread, False)


def takes_no_keys(hwnd) -> bool:
    """Is this window in front, but without the keyboard? That happens when another one came
    forward and was sent back within milliseconds: this one then hears that it is not active any
    more only after it has become active again."""
    info = GUITHREADINFO(cbSize=ctypes.sizeof(GUITHREADINFO))
    known = user32.GetGUIThreadInfo(0, ctypes.byref(info)) and info.hwndActive  # of the program that gets the keys
    return not known and foreground() == hwnd and not user32.IsHungAppWindow(hwnd)


def _leads(hwnd) -> bool:
    """Is this the foreground window, or has it given that to a dialog or a bar of its own?"""
    h = foreground()
    for _ in range(8):
        if not h or h == hwnd:
            break
        h = owner(h)
    return h == hwnd != 0


def focus_window(hwnd) -> bool:
    """Bring a window to the front. Returns True when it is the foreground window."""
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        time.sleep(0.25)
    if foreground() == hwnd:
        if takes_no_keys(hwnd):
            user32.SetForegroundWindow(hwnd)
        return True
    _activate(hwnd, True)
    time.sleep(0.1)
    if not _leads(hwnd):
        # Tapping Alt lets this process change the foreground window.
        _send([_key(0x12), _key(0x12, 0, KEYEVENTF_KEYUP)])
        user32.SetForegroundWindow(hwnd)
        time.sleep(0.1)
    if not _leads(hwnd):
        user32.SwitchToThisWindow(hwnd, True)
        time.sleep(0.2)
    if not _leads(hwnd):
        _click_title(hwnd)  # a notification that wants an answer keeps the focus otherwise
    if takes_no_keys(hwnd):
        user32.SetForegroundWindow(hwnd)
    # Windows lets no other program come forward by itself while the front one is in use, that
    # is, after it got some input. The steps above lift that lock, and a browser clicked in the
    # background would jump to the front. A key that does not exist puts it back.
    _send([_key(0xE8), _key(0xE8, 0, KEYEVENTF_KEYUP)])
    return _leads(hwnd)


_front_locks: set[str] = set()


def lock_front(on: bool, why: str) -> None:
    """Ask Windows to let no program bring itself to the front (the person still can). Locks for
    different reasons can overlap: the end of the last one ends it."""
    if on:
        _front_locks.add(why)
        _send([_key(0xE8), _key(0xE8, 0, KEYEVENTF_KEYUP)])  # only who sent the last input may ask
    else:
        _front_locks.discard(why)
    if on or not _front_locks:
        user32.LockSetForegroundWindow(1 if on else 2)


def hand_back(hwnd) -> None:
    """Make the person's window the active one again, at once."""
    _activate(hwnd)
    _send([_key(0xE8), _key(0xE8, 0, KEYEVENTF_KEYUP)])  # see focus_window
    end = time.time() + 0.06
    while time.time() < end and foreground() == hwnd:
        time.sleep(0.004)
        if takes_no_keys(hwnd):
            user32.SetForegroundWindow(hwnd)  # not joined to its thread: that would do nothing


# ---------------------------------------------------------------- pause switch

class PauseSwitch:
    """Lets the person stop the model at any time.

    - Ctrl+Alt+End toggles pause (global hotkey).
    - Moving the mouse into the top-left corner of the main screen also pauses.
    """

    def __init__(self, on_change=None):
        self._paused = False
        self._on_change = on_change
        self._lock = threading.Lock()
        self.hotkey_ok = False
        t = threading.Thread(target=self._hotkey_loop, name="gcu-hotkey", daemon=True)
        t.start()

    def _hotkey_loop(self):
        MOD_ALT, MOD_CONTROL, MOD_NOREPEAT = 0x1, 0x2, 0x4000
        if not user32.RegisterHotKey(None, 1, MOD_ALT | MOD_CONTROL | MOD_NOREPEAT, 0x23):  # End
            return
        self.hotkey_ok = True
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == 0x0312:  # WM_HOTKEY
                self.set(not self.paused, "hotkey Ctrl+Alt+End")

    @property
    def paused(self) -> bool:
        return self._paused

    def set(self, value: bool, why: str = "") -> None:
        with self._lock:
            changed = value != self._paused
            self._paused = value
        if changed:
            user32.MessageBeep(0x30 if value else 0x40)
            if self._on_change:
                self._on_change(value, why)

    def check(self) -> str | None:
        """Return a reason string when control is paused, else None."""
        p = wintypes.POINT()
        # GetCursorPos fails while a UAC prompt or the lock screen is up: that is not
        # the person moving the mouse into the corner.
        if user32.GetCursorPos(ctypes.byref(p)) and p.x <= 2 and p.y <= 2 and not secure_desktop():
            self.set(True, "mouse moved to the top-left corner")
        if self._paused:
            return (
                "Computer control is PAUSED by the person at the computer "
                "(they pressed Ctrl+Alt+End or moved the mouse to the top-left corner). "
                "Do not retry. Tell the person and wait until they say to continue."
            )
        return None


APPROVAL_TITLE = "Gemini Computer Use: allow access?"


def app_frozen(pid: int) -> bool:
    """True when a visible window of the process does not answer within 2 s. Asking such a
    window for its UI Automation tree can block for as long as it stays frozen."""
    send = ctypes.WinDLL("user32").SendMessageTimeoutW
    send.argtypes = [wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t,
                     wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
    send.restype = ctypes.c_ssize_t
    for w in list_windows():
        if w.pid == pid:
            out = ctypes.c_size_t()
            if user32.IsHungAppWindow(w.hwnd) or not send(w.hwnd, 0, 0, 0, 0x2, 2000, ctypes.byref(out)):  # WM_NULL
                return True
    return False


def close_window_titled(title: str) -> None:
    """Dismiss a Yes/No message box (it ignores WM_CLOSE) by pressing its No button."""
    user32.FindWindowW.restype = wintypes.HWND
    user32.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
    hwnd = user32.FindWindowW("#32770", title)
    if hwnd:
        user32.PostMessageW(hwnd, 0x0111, 7, 0)  # WM_COMMAND, IDNO


def message_box(text: str, title: str, timeout_ms: int) -> bool:
    """Show a Yes/No box on top of everything. True only when the person clicks Yes."""
    return message_box_code(text, title, timeout_ms) == 6


def message_box_code(text: str, title: str, timeout_ms: int) -> int:
    """Yes/No box; returns 6 (Yes), 7 (No) or 32000 (timed out)."""
    MB_YESNO, MB_ICONQUESTION, MB_TOPMOST, MB_SETFOREGROUND, MB_DEFBUTTON2 = 0x4, 0x20, 0x40000, 0x10000, 0x100
    fn = user32.MessageBoxTimeoutW
    fn.argtypes = (wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT, wintypes.WORD, wintypes.DWORD)
    fn.restype = ctypes.c_int
    res = fn(None, text, title, MB_YESNO | MB_ICONQUESTION | MB_TOPMOST | MB_SETFOREGROUND | MB_DEFBUTTON2, 0, timeout_ms)
    return res
