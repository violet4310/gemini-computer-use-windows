"""The clipboard, which the person and Gemini share.

To paste a text or a screenshot, the clipboard is borrowed: everything that was on it (text,
formatted text, a picture, copied files) is put back afterwards, nothing borrowed shows up in
the clipboard history (Win+V), and what the person copies in the meantime stays.

When Gemini itself copies and pastes, the two are kept apart as well: Gemini pastes what it
has copied, never what the person has copied since, and soon after that the person has their
own things back. What Gemini copies and does not paste stays: perhaps that was the task.
"""

from __future__ import annotations

import contextlib
import ctypes
import re
import threading
import time

import win32clipboard as cb

TEXT, PICTURE = 13, 8  # CF_UNICODETEXT, CF_DIB
# These hold handles, not data. Windows makes them again from the other formats.
_HANDLES = {2, 3, 9, 14} | set(range(0x80, 0x90)) | set(range(0x200, 0x400))
_PRIVATE = ("DataObject", "Ole Private Data")  # of no use without the program that copied
_NOT_IN_HISTORY = cb.RegisterClipboardFormat("ExcludeClipboardContentFromMonitorProcessing")
_BORROWED = cb.RegisterClipboardFormat("gcu-borrowed")
_PUT_BACK = cb.RegisterClipboardFormat("gcu-put-back")
_MOST, _LONGEST = 100_000_000, 1.5  # bytes and seconds: some programs make a format only when asked


def _open() -> None:
    for attempt in range(30):
        try:
            cb.OpenClipboard()
            return
        except Exception:  # noqa: BLE001 - another program has it open
            if attempt == 29:
                raise
            time.sleep(0.05)


def _name(fmt: int) -> str:
    try:
        return cb.GetClipboardFormatName(fmt)
    except Exception:  # noqa: BLE001 - a standard format has no name
        return ""


def _read() -> list[tuple[int, bytes]]:
    out, size, end, fmt = [], 0, time.time() + _LONGEST, cb.EnumClipboardFormats(0)
    while fmt:
        if fmt not in _HANDLES and size < _MOST and time.time() < end and _name(fmt) not in _PRIVATE:
            with contextlib.suppress(Exception):
                data = cb.GetGlobalMemory(cb.GetClipboardDataHandle(fmt))
                out.append((fmt, data))
                size += len(data)
        fmt = cb.EnumClipboardFormats(fmt)
    return out


def _write(contents: list) -> None:
    cb.EmptyClipboard()
    for fmt, data in contents:
        if fmt in (1, 7, TEXT) and isinstance(data, bytes):
            data = data[:-1]  # pywin32 adds a zero byte to these
        with contextlib.suppress(Exception):
            cb.SetClipboardData(fmt, data)
    if contents and _NOT_IN_HISTORY not in dict(contents):
        cb.SetClipboardData(_NOT_IN_HISTORY, b"\0\0\0\0")
        cb.SetClipboardData(_PUT_BACK, b"\0")  # so this was not the wish of the program that copied


def lines(text: str) -> str:
    """A text as Windows programs put it on the clipboard."""
    return text.replace("\r\n", "\n").replace("\n", "\r\n")


def still_borrowed() -> bool:
    """False once somebody else has put something on the clipboard."""
    return bool(cb.IsClipboardFormatAvailable(_BORROWED))


@contextlib.contextmanager
def borrowed(contents: list):
    """Have this on the clipboard, then give the clipboard back as it was."""
    with _lock:
        _open()
        try:
            copy = _copy.is_there()
            old = _read()
            _write([*contents, (_BORROWED, b"\0")])
        finally:
            cb.CloseClipboard()
        try:
            yield
        finally:
            with contextlib.suppress(Exception):
                _open()
                try:
                    back = still_borrowed() or _is_empty()  # else the person has copied something new
                    if back:
                        _write(old)
                finally:
                    cb.CloseClipboard()
                if back and copy:
                    _copy.number = _number()


# ------------------------------------------------------------ what Gemini copies

KEEP = 20  # seconds after Gemini's last paste until the person has their own things back
FORGET = 600  # seconds until a copy that is not used any more is forgotten
_COPY = {frozenset(k) for k in ((0x11, 0x43), (0x11, 0x58), (0x11, 0x2D))}  # Ctrl+C, Ctrl+X, Ctrl+Insert
_PASTE = {frozenset(k) for k in ((0x11, 0x56), (0x10, 0x2D), (0x11, 0x10, 0x56))}  # Ctrl+V, Shift+Insert, Ctrl+Shift+V
_BUTTON = re.compile(r"[\W_]*(?:(?P<copy>复制|剪切|拷贝|copy\b|cut\b)|粘贴|paste\b)", re.I)
_FILES = 15  # CF_HDROP
_EFFECT = cb.RegisterClipboardFormat("Preferred DropEffect")  # of copied files; 2 = move them
_lock = threading.RLock()


def _number() -> int:
    """Changes whenever something is put on the clipboard."""
    return ctypes.windll.user32.GetClipboardSequenceNumber()


def _is_empty() -> bool:
    """Files that were cut are gone from the clipboard after the paste."""
    return not ctypes.windll.user32.CountClipboardFormats()  # pywin32 takes the answer 0 for an error


def _contents() -> list | None:
    try:
        _open()
    except Exception:  # noqa: BLE001 - another program does not let go of it
        return None
    try:
        return _read()
    finally:
        cb.CloseClipboard()


def _is_secret(contents: list) -> bool:
    """Did the program that copied this ask that nobody keeps it, as password managers do?"""
    kept = dict(contents)
    return _NOT_IN_HISTORY in kept and _PUT_BACK not in kept


class _Copy:
    """The last thing that Gemini copied."""

    def __init__(self):
        self.contents: list | None = None  # None: nothing, or it was long ago
        self.person: list | None = None  # what was on the clipboard before, until it is put back
        self.number = 0  # of the clipboard as long as the copy is on it
        self.due, self.timer = 0.0, None

    def is_there(self) -> bool:
        return self.number == _number()

    def later(self, seconds: float, what) -> None:
        if self.timer:
            self.timer.cancel()
        self.due, self.timer = time.time() + seconds, threading.Timer(seconds, what)
        self.timer.daemon = True
        self.timer.start()

    def put_back(self) -> None:
        with _lock:
            if time.time() < self.due - 0.1:  # Gemini has just used it again
                return
            if self.person is not None:
                with contextlib.suppress(Exception):
                    _open()
                    try:
                        if self.is_there() or _is_empty():
                            _write([] if _is_secret(self.person) else self.person)
                    finally:
                        cb.CloseClipboard()
            self.person, self.number = None, 0
            self.later(FORGET, self.forget)

    def forget(self) -> None:
        with _lock:
            if time.time() >= self.due - 0.1:
                self.contents = self.person = None


_copy = _Copy()


@contextlib.contextmanager
def _copying(wait: float):
    """Around something that copies. The list that this gives has an entry afterwards if it did."""
    with _lock:
        before, done = _number(), []
        person = _copy.person if _copy.is_there() else _contents()
        yield done
        end = time.time() + wait
        while _number() == before and time.time() < end:
            time.sleep(0.02)
        if _number() == before:
            return
        seen = before
        while seen != _number():  # until the program is ready with it
            seen = _number()
            time.sleep(0.1)
        _copy.contents, _copy.person = _contents(), person
        _copy.number = _number()  # some formats are only made when they are read, and that counts
        _copy.later(FORGET, _copy.forget)
        done.append(True)


@contextlib.contextmanager
def _pasting():
    """Around something that pastes."""
    with _lock:
        if _copy.contents is None or _copy.is_there():
            yield  # without a copy of Gemini's, what the person has copied is what they mean
        else:
            with borrowed(_copy.contents):
                yield
                time.sleep(1.5 if _FILES in dict(_copy.contents) else 0.5)  # until the program has read it
        if _copy.contents is not None:
            if dict(_copy.contents).get(_EFFECT, b"")[:1] == b"\2":
                _copy.contents = []  # the files are not there any more: another paste finds nothing
            _copy.later(KEEP, _copy.put_back)


def copy(text: str) -> None:
    """Copy a text for Gemini, as Ctrl+C would."""
    with _copying(0.5):
        _open()
        try:
            cb.EmptyClipboard()
            cb.SetClipboardText(lines(text), TEXT)
        finally:
            cb.CloseClipboard()


def to_paste() -> str:
    """The text that Ctrl+V would paste for Gemini."""
    with _lock:
        contents = _copy.contents if _copy.contents is not None else _contents()
    return dict(contents or []).get(TEXT, b"").decode("utf-16-le", "ignore").split("\0")[0]


@contextlib.contextmanager
def around_keys(vks: list[int], terminal: bool = False):
    """Around a key combination that may copy or paste. The list that this gives holds what the
    model should know about it."""
    keys, notes = frozenset(vks), []
    if keys in _COPY and not terminal:  # there Ctrl+C stops a program
        with _copying(1.0) as done:
            yield notes
        if not done:
            notes.append(" The clipboard has not changed: perhaps nothing is selected.")
    elif keys in _PASTE:
        with _pasting():
            yield notes
    else:
        yield notes


@contextlib.contextmanager
def around_click(role: str, name: str):
    """Around a click on a control, which may be a button or a menu entry that copies or pastes."""
    known = len(name) < 25 and role not in ("ListItem", "TreeItem", "DataItem", "Edit")  # not a file of that name
    what = _BUTTON.match(name) if known else None
    if what is None:
        yield
    elif what["copy"]:
        with _copying(0.6):
            yield
    else:
        with _pasting():
            yield
