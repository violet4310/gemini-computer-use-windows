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
    sent = user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))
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
    if not user32.SetCursorPos(int(x), int(y)):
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
    steps = 12
    for i in range(1, steps + 1):
        move(round(x1 + (x2 - x1) * i / steps), round(y1 + (y2 - y1) * i / steps))
        time.sleep(0.02)
    time.sleep(0.08)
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
    """Put text on the clipboard and press Ctrl+V, then restore the old clipboard text."""
    import win32clipboard as cb

    old = None
    try:
        cb.OpenClipboard()
        try:
            if cb.IsClipboardFormatAvailable(13):
                old = cb.GetClipboardData(13)
        finally:
            cb.CloseClipboard()
    except Exception:
        old = None
    _set_clip(text)
    time.sleep(0.05)
    press_combo("ctrl+v")
    time.sleep(0.25)
    if old is not None:
        try:
            _set_clip(old)
        except Exception:
            pass


def _set_clip(text: str) -> None:
    import win32clipboard as cb

    for _ in range(10):
        try:
            cb.OpenClipboard()
            break
        except Exception:
            time.sleep(0.05)
    try:
        cb.EmptyClipboard()
        cb.SetClipboardData(13, text)
    finally:
        cb.CloseClipboard()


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


def _class(hwnd) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def window_pid(hwnd) -> int:
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


_exe_cache: dict[int, str] = {}


def process_name(pid: int) -> str:
    if pid in _exe_cache:
        return _exe_cache[pid]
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
    _exe_cache[pid] = name
    return name


def window_rect(hwnd) -> tuple[int, int, int, int]:
    r = wintypes.RECT()
    # DWMWA_EXTENDED_FRAME_BOUNDS: the visible frame, without the invisible resize border.
    if dwmapi.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(r), ctypes.sizeof(r)) != 0:
        user32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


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


def foreground() -> int:
    return user32.GetForegroundWindow() or 0


def top_level(hwnd) -> int:
    return user32.GetAncestor(hwnd, 2) or hwnd  # GA_ROOT


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


def idle_seconds() -> float:
    """Seconds since the last keyboard or mouse input (real or sent by a program)."""
    info = LASTINPUTINFO(ctypes.sizeof(LASTINPUTINFO), 0)
    if not user32.GetLastInputInfo(ctypes.byref(info)):
        return 0.0
    return ((kernel32.GetTickCount() - info.dwTime) & 0xFFFFFFFF) / 1000.0


def window_at(x: int, y: int) -> int:
    h = user32.WindowFromPoint(wintypes.POINT(int(x), int(y)))
    return top_level(h) if h else 0


def focus_window(hwnd) -> bool:
    """Bring a window to the front. Returns True when it is the foreground window."""
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        time.sleep(0.25)
    if foreground() == hwnd:
        return True
    fg = foreground()
    cur = kernel32.GetCurrentThreadId()
    fg_thread = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    attached = False
    if fg_thread and fg_thread != cur:
        attached = bool(user32.AttachThreadInput(cur, fg_thread, True))
    try:
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    finally:
        if attached:
            user32.AttachThreadInput(cur, fg_thread, False)
    time.sleep(0.1)
    if foreground() != hwnd:
        # Tapping Alt lets this process change the foreground window.
        _send([_key(0x12), _key(0x12, 0, KEYEVENTF_KEYUP)])
        user32.SetForegroundWindow(hwnd)
        time.sleep(0.1)
    if foreground() != hwnd:
        user32.SwitchToThisWindow(hwnd, True)
        time.sleep(0.2)
    return foreground() == hwnd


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
