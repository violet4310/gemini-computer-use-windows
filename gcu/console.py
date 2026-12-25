"""Keys for a classic console window (cmd or PowerShell without Windows Terminal), written straight
into the console's input: the window need not be active, nor even visible.

    python -m gcu.console <process id>      the keys come as JSON on stdin

Posted window messages do not do here. The console merges equal letters that wait in its queue into
one event with a count, and .NET, so PowerShell, then reads one letter too many ("ERRROR"). And with
Ctrl held down they need the real keyboard. A process can be attached to only one console at a time,
so this runs as a small process of its own.
"""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import time
from ctypes import wintypes

SHIFT, CTRL, ALT, ENHANCED = 0x10, 0x08, 0x02, 0x100  # dwControlKeyState
# The console turns Ctrl+C into a signal; it edits the line itself; the program takes the mouse, or
# the mouse marks text (and a right click pastes)
PROCESSED_INPUT, LINE_INPUT, MOUSE_INPUT, QUICK_EDIT = 0x1, 0x2, 0x10, 0x40
CTRL_C = "ctrl+c"
MOUSE = "mouse"  # asks whether the program takes the mouse
ESCAPE = [0x1B, 27, 0]
EXTENDED = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E}  # Page Up ... Delete
# Combinations with Ctrl that the console's window answers itself: paste, find, mark, scroll
OF_THE_WINDOW = {0x56, 0x46, 0x4D, 0x21, 0x22, 0x26, 0x28}


class KEY(ctypes.Structure):
    _fields_ = [("down", wintypes.BOOL), ("count", wintypes.WORD), ("vk", wintypes.WORD),
                ("scan", wintypes.WORD), ("char", wintypes.WORD), ("state", wintypes.DWORD)]


class RECORD(ctypes.Structure):
    _fields_ = [("type", wintypes.WORD), ("key", KEY)]


class SELECTION(ctypes.Structure):
    _fields_ = [("flags", wintypes.DWORD), ("anchor", wintypes._COORD), ("area", wintypes.SMALL_RECT)]


def text_keys(text: str) -> list:
    """[virtual key, UTF-16 unit, control state] for every character; a line break is Enter."""
    out, data = [], text.replace("\r\n", "\n").replace("\n", "\r").encode("utf-16-le")
    for i in range(0, len(data), 2):
        unit = data[i] | data[i + 1] << 8
        code = ctypes.windll.user32.VkKeyScanW(wintypes.WCHAR(chr(unit))) if unit < 0x80 else -1
        plain = code != -1 and not code >> 8 & 6  # typed with no other key than Shift
        out.append([code & 0xFF if plain else 0, unit, SHIFT if plain and code >> 8 & 1 else 0])
    return out


def combo_key(vks: list[int]) -> list | str | None:
    """The same for one key, perhaps with Ctrl or Shift held down. None for what goes to the
    console's window, not to the program in it."""
    held, key = set(vks[:-1]), vks[-1]
    ctrl, shift = 0x11 in held, 0x10 in held
    if held - {0x10, 0x11} or ctrl and (shift or key in OF_THE_WINDOW) or key in (0x10, 0x11, 0x12, 0x5B, 0x5C):
        return None
    if ctrl:
        if key == 0x43:
            return CTRL_C
        return [key, key - 0x40 if 0x41 <= key <= 0x5A else 0x7F if key == 0x08 else 0, CTRL]
    char = {0x0D: 13, 0x09: 9, 0x08: 8, 0x1B: 27, 0x20: 32}.get(key, 0)
    if not char and (0x30 <= key <= 0x5A or 0xBA <= key <= 0xE2):
        buf, state = ctypes.create_unicode_buffer(4), (ctypes.c_ubyte * 256)()
        state[0x10] = 0x80 if shift else 0
        if ctypes.windll.user32.ToUnicode(key, 0, state, buf, 4, 4) == 1:  # 4: leaves the keyboard's state alone
            char = ord(buf.value)
    return [key, char, SHIFT * shift]


def _helper(pid: int, what: list | str) -> int:
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    try:
        return subprocess.run([sys.executable, "-m", "gcu.console", str(pid)], input=json.dumps(what), text=True,
                              env=dict(os.environ, PYTHONPATH=root), capture_output=True, timeout=30,
                              creationflags=0x08000000).returncode  # CREATE_NO_WINDOW
    except (OSError, subprocess.TimeoutExpired):
        return -1


def send(pid: int, keys: list) -> bool:
    """Hand keys to the console that this process runs in. False if it does not take them."""
    return _helper(pid, keys) == 0


def takes_mouse(pid: int) -> bool:
    """Does the program in this console use mouse clicks? (Few do.)"""
    return _helper(pid, MOUSE) == 0


def main() -> int:
    keys, k = json.load(sys.stdin), ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.restype = k.GetConsoleWindow.restype = wintypes.HANDLE
    k.FreeConsole()
    if not k.AttachConsole(int(sys.argv[1])):
        return 2
    k.SetConsoleCtrlHandler(None, True)  # Ctrl+C is not meant for this process
    conin = wintypes.HANDLE(k.CreateFileW("CONIN$", 0xC0000000, 3, None, 3, 0, None))
    mode, done, marked = wintypes.DWORD(), wintypes.DWORD(), SELECTION()
    if not k.GetConsoleMode(conin, ctypes.byref(mode)):
        return 3
    if keys == MOUSE:
        return 0 if mode.value & (MOUSE_INPUT | QUICK_EDIT) == MOUSE_INPUT else 7
    if mode.value & LINE_INPUT and any(key != CTRL_C and key[2] & CTRL and key[1] == 1 for key in keys):
        return 4  # Ctrl+A would be typed into the line as a character

    # A click into the window starts marking text, and everything stands still until that ends.
    end = time.time() + 2
    while k.GetConsoleSelectionInfo(ctypes.byref(marked)) and marked.flags & 1 and time.time() < end:
        ctypes.windll.user32.PostMessageW(wintypes.HWND(k.GetConsoleWindow()), 0x100, 0x1B, 0x00010001)  # Escape
        time.sleep(0.1)

    def write(part: list) -> bool:
        records = []
        for vk, char, state in part:
            scan = ctypes.windll.user32.MapVirtualKeyW(vk, 0) if vk else 0
            for down in (1, 0):
                records.append(RECORD(1, KEY(down, 1, vk, scan, char, state | (ENHANCED if vk in EXTENDED else 0))))
        for i in range(0, len(records), 2000):  # only an event written singly is merged with the one before it
            some = records[i:i + 2000]
            if not k.WriteConsoleInputW(conin, (RECORD * len(some))(*some), len(some), ctypes.byref(done)):
                return False
        return True

    waiting: list = []
    for key in [*keys, None]:
        if key is not None and key != CTRL_C:
            waiting.append(key)
            continue
        if waiting and not write(waiting):
            return 5
        waiting = []
        if key == CTRL_C:
            if keys[0] != CTRL_C:
                time.sleep(0.3)  # until the program has read what comes before it
            k.GetConsoleMode(conin, ctypes.byref(mode))
            if not mode.value & PROCESSED_INPUT:
                write([[0x43, 3, CTRL]])
                continue
            if mode.value & LINE_INPUT:
                write([ESCAPE])  # the signal alone would leave a half-typed line there
            if not k.GenerateConsoleCtrlEvent(0, 0):
                return 6
            time.sleep(0.2)
    return 0


if __name__ == "__main__":
    sys.exit(main())
