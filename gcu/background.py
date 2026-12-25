"""Act on a window without the mouse, the keyboard or the focus, so the person at the
computer can go on working.

state/background.txt (read again all the time) or GCU_BACKGROUND decides when:
  auto    (default) while the person is at the computer: some mouse or keyboard input that
          did not come from this program within the last ten minutes, or a video, a meeting or
          something else that fills the screen or keeps it on
  always
  never   always the real mouse and keyboard

Two ways are tried; the real mouse and keyboard are the fallback (see desktop.py):
  1. the control's own UI Automation action (press, tick, select, set the text, scroll)
  2. mouse and key messages posted to the window, only for the kinds of window known to take
     them (many programs ignore them and ask Windows where the real mouse is)
"""

from __future__ import annotations

import contextlib
import ctypes
import dataclasses
import os
import re
import threading
import time
from ctypes import wintypes

import comtypes

from . import clipboard, winapi
from .unseen import held_back

MODE_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "state", "background.txt")
PERSON_RECENT = 600  # seconds

INVOKE, VALUE, RANGE, SCROLL, EXPAND, SELECT, TOGGLE, INTO_VIEW = 10000, 10002, 10003, 10004, 10005, 10010, 10015, 10017
TEXT, LEGACY = 10014, 10018
PATTERNS = {INVOKE: "Invoke", VALUE: "Value", RANGE: "RangeValue", SCROLL: "Scroll", EXPAND: "ExpandCollapse",
            SELECT: "SelectionItem", TOGGLE: "Toggle", INTO_VIEW: "ScrollItem", TEXT: "Text", LEGACY: "LegacyIAccessible"}
P_FOCUS, P_PASSWORD, P_CAN_SCROLL = 30008, 30019, 30034
# What a plain left click does to each kind of control. A list item is only selected: its
# Invoke is what a double click does.
CLICK = {
    "Button": (INVOKE, TOGGLE, EXPAND), "SplitButton": (INVOKE,), "Link": (INVOKE,),
    "CheckBox": (TOGGLE, INVOKE), "RadioButton": (SELECT, INVOKE), "TabItem": (SELECT, INVOKE),
    "MenuItem": (EXPAND, INVOKE, TOGGLE), "ComboBox": (EXPAND,),
    "ListItem": (SELECT,), "TreeItem": (SELECT,), "DataItem": (SELECT,),
}
FIELDS = ("Edit", "ComboBox")
CHROMIUM, WINFORMS, TK, PAINT = "Chrome_WidgetWin", "WindowsForms10.", "TkTopLevel", "MSPaintApp"
WPF = winapi.WPF


def mode() -> str:
    try:
        with open(MODE_FILE, encoding="utf-8-sig") as f:
            word = f.read(20)
    except (OSError, ValueError):
        word = os.environ.get("GCU_BACKGROUND", "")
    word = word.strip().lower()
    return word if word in ("always", "never") else "auto"


def wanted() -> bool:
    m = mode()
    if m != "auto":
        return m == "always"
    return winapi.person_idle() < PERSON_RECENT or winapi.watching()


def _pattern(uia, el, pid):
    p = el.GetCurrentPattern(pid)
    return p.QueryInterface(getattr(uia.mod, "IUIAutomation%sPattern" % PATTERNS[pid])) if p else None


def _native_button(item) -> int:
    """The window handle of a classic Windows button, tick box or radio button."""
    if item.role not in ("Button", "CheckBox", "RadioButton"):
        return 0
    try:
        h = item.el.CurrentNativeWindowHandle or 0
        return h if h and "BUTTON" in winapi._class(h).upper() else 0
    except Exception:  # noqa: BLE001
        return 0


def _aside(fn, wait: float = 1.5) -> bool:
    """Run fn on its own thread and wait only a little: pressing a button that opens a dialog
    may not return before the dialog is closed. False if fn failed."""
    failed = []

    def job():
        comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
        try:
            fn()
        except Exception as ex:  # noqa: BLE001
            failed.append(ex)
        finally:
            comtypes.CoUninitialize()

    t = threading.Thread(target=job, daemon=True)
    t.start()
    t.join(wait)
    return not failed


def press(uia, item) -> str:
    """Do what a left click on this control does. Returns the way it was done, or ""."""
    if item.el is None or "disabled" in item.flags:
        return ""
    button = _native_button(item)
    if button:
        # Not Invoke: that returns only when a dialog the button opens is closed, and the
        # dialog's controls cannot be read until then.
        winapi.user32.PostMessageW(wintypes.HWND(button), 0x00F5, 0, 0)  # BM_CLICK
        return "message"
    ways = CLICK.get(item.role, ())
    if ways == (SELECT,):
        # To invoke an entry of a list opens it, as a double click does. In Store apps it is the plain click.
        with contextlib.suppress(Exception):
            ways = (INVOKE, SELECT) if item.el.CurrentFrameworkId == "XAML" else ways
    for pid in ways:
        if pid == TOGGLE and is_wpf(item.hwnd):
            continue  # that would change the picture of the button, but not run what the program does on a click
        try:
            p = _pattern(uia, item.el, pid)
            if p is None:
                continue
            if pid == EXPAND:
                state = p.CurrentExpandCollapseState
                if state == 3 and item.role != "Button":  # nothing to open: a plain menu entry. (A browser's menu button says so too.)
                    continue
                act = p.Collapse if state in (1, 2) else p.Expand
            else:
                act = {INVOKE: "Invoke", SELECT: "Select", TOGGLE: "Toggle"}[pid]
                act = getattr(p, act)
        except Exception:  # noqa: BLE001  (gone, or the pattern does not work here)
            continue
        if _aside(act):
            return PATTERNS[pid]
    return ""


def list_entry(uia, item, x: int, y: int):
    """The entry of a list that is at this point now and that the control is, or is a cell of."""
    try:
        el = item.el
        if el.CurrentControlType != 50007:  # ListItem
            el = uia.iuia.ControlViewWalker.GetParentElement(el)
        r = el.CurrentBoundingRectangle
        return el if el.CurrentControlType == 50007 and r.left <= x < r.right and r.top <= y < r.bottom else None
    except Exception:  # noqa: BLE001
        return None


def select(uia, entry) -> bool:
    """Select an entry of a list, unless it is selected already (perhaps with others)."""
    try:
        p = _pattern(uia, entry, SELECT)
        if not p.CurrentIsSelected:
            p.Select()
            time.sleep(0.2)
        return bool(p.CurrentIsSelected)
    except Exception:  # noqa: BLE001
        return False


def close_list(uia, items) -> None:
    """Choosing an entry through UI Automation leaves the drop-down list open: close it."""
    for it in items:
        if it.role == "ComboBox" and "expanded" in it.flags and it.el is not None:
            try:
                p = _pattern(uia, it.el, EXPAND)
                if p is not None and p.CurrentExpandCollapseState == 1:
                    _aside(p.Collapse)
            except Exception:  # noqa: BLE001
                continue


def open_item(uia, item) -> bool:
    """Do what a double click on an entry of a list does: open it."""
    if item.el is None or item.role not in ("ListItem", "TreeItem", "DataItem") and not is_cell(item):
        return False
    try:
        p = _pattern(uia, item.el, INVOKE)
        return p is not None and _aside(p.Invoke)
    except Exception:  # noqa: BLE001
        return False


def into_view(uia, item) -> bool:
    """Scroll the page or list until this control shows."""
    try:
        p = _pattern(uia, item.el, INTO_VIEW)
        if p is None:
            return False
        p.ScrollIntoView()
        time.sleep(0.3)
        return True
    except Exception:  # noqa: BLE001
        return False


def scroll(uia, hwnd: int, x: int, y: int, direction: str, amount: int) -> str:
    """Scroll the innermost area at a point that can still move that way. Returns "moved",
    "end" (it is there already) or "" (no such area)."""
    upright = direction in ("up", "down")
    ahead = direction in ("down", "right")
    try:
        found = uia.iuia.ElementFromHandle(hwnd).FindAll(5, uia.iuia.CreatePropertyCondition(P_CAN_SCROLL, True))
    except Exception:  # noqa: BLE001
        return ""
    areas = []
    for i in range(min(found.Length, 300)):
        try:
            e = found.GetElement(i)
            r = e.CurrentBoundingRectangle
            if not (r.left <= x < r.right and r.top <= y < r.bottom):
                continue
            p = _pattern(uia, e, SCROLL)
            if p is not None and (p.CurrentVerticallyScrollable if upright else p.CurrentHorizontallyScrollable):
                areas.append(((r.right - r.left) * (r.bottom - r.top), p, r.bottom - r.top if upright else r.right - r.left))
        except Exception:  # noqa: BLE001
            continue
    result = ""
    for _, p, size in sorted(areas, key=lambda a: a[0]):
        try:
            where = (lambda: p.CurrentVerticalScrollPercent) if upright else (lambda: p.CurrentHorizontalScrollPercent)
            old, shown = where(), p.CurrentVerticalViewSize if upright else p.CurrentHorizontalViewSize
            if old >= 99.9 if ahead else old <= 0.1:
                result = "end"
                continue
            # one notch of the wheel moves about 100 pixels
            notch = 100 * (winapi.user32.GetDpiForWindow(wintypes.HWND(hwnd)) or 96) / 96
            hidden = size * (100 / shown - 1) if 0 < shown < 100 else size
            step = 100 * notch * max(1, amount) / max(hidden, 1)
            new = min(100.0, max(0.0, old + (step if ahead else -step)))
            p.SetScrollPercent(-1 if upright else new, new if upright else -1)
            for _ in range(20):
                time.sleep(0.03)
                if abs(where() - old) > 0.001:
                    return "moved"
        except Exception:  # noqa: BLE001
            continue
    return result


def is_cell(item) -> bool:
    """A cell of a table or a property list in a WinForms program, which newer ones report as a text field."""
    try:
        own = winapi._class(item.el.CurrentNativeWindowHandle or 0).upper()
        return item.role == "Edit" and winapi._class(item.hwnd).startswith(WINFORMS) and "EDIT" not in own
    except Exception:  # noqa: BLE001
        return False


def is_field(uia, item) -> bool:
    """A one-line text field whose text can be set directly."""
    if item is None or item.el is None or "disabled" in item.flags or item.role not in FIELDS and not is_number(item) \
            and not (item.role == "Group" and date_parts(uia, item.el)):
        return False
    try:
        if is_cell(item) or is_list(item.el):
            return False  # the program would not hear that its text was set
        p = _pattern(uia, item.el, VALUE)
        return p is not None and not p.CurrentIsReadOnly
    except Exception:  # noqa: BLE001
        return False


def is_number(item) -> bool:
    """Is this a field of a web page for a number? (The parts of one for a date have no text of their own.)"""
    try:
        return item.role == "Spinner" and item.el.CurrentFrameworkId == "Chrome" and bool(item.el.GetCurrentPropertyValue(30040))
    except Exception:  # noqa: BLE001 - 30040: has the Text pattern
        return False


def is_password(item) -> bool:
    try:
        return bool(item.el.CurrentIsPassword)
    except Exception:  # noqa: BLE001
        return "password" in item.flags


def fill(uia, item, text: str, replace: bool) -> str | None:
    """Put text into a field (at the end, or in place of what it holds). Returns what the
    field holds afterwards, or None if nothing was changed."""
    try:
        p = _pattern(uia, item.el, VALUE)
        old = p.CurrentValue or ""
        want = text if replace else old + text
        p.SetValue(want)
        now = old
        for n in range(30):  # web pages report the new text a moment later
            now = p.CurrentValue or ""
            if now == want or now != old and n > 6:
                break
            time.sleep(0.05)
        return now
    except Exception:  # noqa: BLE001
        return None


def into_store_app(item) -> None:
    """Give a field of a Store app (Settings, for example) the focus within its program: what is filled in
    then counts as typed, and a search box shows what it has found. These programs ignore posted keys."""
    core = next((h for h in winapi.children(item.hwnd) if winapi._class(h) == "Windows.UI.Core.CoreWindow"), 0) \
        if winapi._class(item.hwnd) == "ApplicationFrameWindow" else 0
    if not core or not _answers(core):
        return
    winapi.lock_front(True, "store")  # or else the window may come to the front
    try:
        with _joined(core) as joined, contextlib.suppress(Exception):
            if joined and not item.el.CurrentHasKeyboardFocus:
                winapi.user32.SetFocus(wintypes.HWND(core))
                for message, active in ((0x6, 1), (0x7, 0)):  # WM_ACTIVATE, WM_SETFOCUS
                    _send_timeout(core, message, active, 0, 2, 1000, ctypes.byref(ctypes.c_size_t()))
                item.el.SetFocus()
                time.sleep(0.2)
    finally:
        winapi.lock_front(False, "store")


def set_number(uia, item, number: float) -> float | None:
    """Move a slider to this number. Returns where it stands then, None if that does not work."""
    try:
        bar = item.el.CurrentNativeWindowHandle or 0
        if "trackbar" in winapi._class(bar).lower():
            return _set_trackbar(bar, number)
        p = _pattern(uia, item.el, RANGE)
        if p is None or p.CurrentIsReadOnly:
            return None
        old, want = p.CurrentValue, min(max(number, p.CurrentMinimum), p.CurrentMaximum)
        _aside(lambda: p.SetValue(want))
        for _ in range(10):
            now = p.CurrentValue
            if abs(now - want) < 1e-6:
                break
            time.sleep(0.05)
        return now if abs(now - want) < 1e-6 or now != old else None
    except Exception:  # noqa: BLE001
        return None


def _set_trackbar(hwnd: int, number: float) -> float:
    """The classic slider of Windows. Its program hears of the move as if the mouse had done it."""
    u = winapi.user32
    want = round(min(max(number, _ask(hwnd, 0x401)), _ask(hwnd, 0x402)))  # TBM_GETRANGEMIN, ...MAX
    _ask(hwnd, 0x405, 1, want)  # TBM_SETPOS
    told = 0x115 if u.GetWindowLongW(hwnd, -16) & 2 else 0x114  # WM_VSCROLL for an upright one, WM_HSCROLL
    for what in ((want & 0xFFFF) << 16 | 4, 8):  # TB_THUMBPOSITION, TB_ENDTRACK
        _ask(u.GetParent(wintypes.HWND(hwnd)), told, what, hwnd)
    return float(_ask(hwnd, 0x400))  # TBM_GETPOS


def _ask(hwnd: int, msg: int, wparam: int = 0, lparam: int = 0) -> int:
    out = ctypes.c_size_t()
    _send_timeout(hwnd, msg, wparam, lparam, 2, 1500, ctypes.byref(out))
    return ctypes.c_int(out.value & 0xFFFFFFFF).value


def several_lines(item) -> bool:
    """Is this a text box that holds more than one line?"""
    if item.role != "Edit" or item.rect[3] - item.rect[1] < 45:
        return False
    try:
        own = item.el.CurrentNativeWindowHandle
        if own and _is_classic_edit(own):
            return bool(winapi.user32.GetWindowLongW(wintypes.HWND(own), -16) & 4)  # ES_MULTILINE
        return (item.el.CurrentFrameworkId or "") != "Chrome" or takes_lines(item.el)
    except Exception:  # noqa: BLE001
        return False


def takes_lines(el) -> bool:
    """Is this a text box of a web page that takes more than one line, however small it is?"""
    try:
        return el.CurrentFrameworkId == "Chrome" and "multiline=true" in (el.GetCurrentPropertyValue(30102) or "")
    except Exception:  # noqa: BLE001 - there is none, or it is gone. 30102 = AriaProperties
        return False


def is_there(uia, page, item) -> bool | None:
    """Is this control of a web page what is at its middle? Not if something else covers it, an open list
    for example, or if it is a link that goes on in the next line. None: nobody knows."""
    try:
        text, walker = _pattern(uia, page.el, TEXT), uia.iuia.RawViewWalker
        text.RangeFromPoint(wintypes.POINT(*item.center))  # the first answer is an estimate
        time.sleep(0.05)
        at = text.RangeFromPoint(wintypes.POINT(*item.center)).GetEnclosingElement()
        while at and not uia.iuia.CompareElements(at, page.el):
            if uia.iuia.CompareElements(at, item.el):
                return True
            at = walker.GetParentElement(at)
        return False
    except Exception:  # noqa: BLE001
        return None


def is_same(uia, el, other) -> bool:
    try:
        return bool(uia.iuia.CompareElements(el, other))
    except Exception:  # noqa: BLE001 - there is none, or it is gone
        return False


def stir(hwnd: int) -> None:
    """Press a key that does nothing. Some pages only look at a field when a key goes up in it, and
    neither a posted letter nor a text that was set is a key."""
    post_combo(hwnd, [0xE8])


def is_list(el) -> bool:
    """Is this a drop-down list of a web page (a <select>)? Its entries cannot be read until it is open."""
    try:
        return el.CurrentControlType == 50003 and el.CurrentFrameworkId == "Chrome" and not el.GetCurrentPropertyValue(30040) \
            and "haspopup=menu" in (el.GetCurrentPropertyValue(30102) or "")  # 30040: has the Text pattern
    except Exception:  # noqa: BLE001
        return False


def is_open(uia, el) -> bool:
    try:
        return _pattern(uia, el, EXPAND).CurrentExpandCollapseState == 1
    except Exception:  # noqa: BLE001
        return False


def entries(uia, el, wait: float = 1) -> list[str]:
    """The entries of a drop-down list of a web page that has just been clicked: it takes a moment to open."""
    end = time.time() + wait
    while time.time() < end:
        with contextlib.suppress(Exception):
            found = el.FindAll(4, uia.iuia.CreatePropertyCondition(30003, 50007))  # ListItem
            if found.Length:
                return [found.GetElement(n).CurrentName or "" for n in range(min(found.Length, 1000))]
        time.sleep(0.03)
    return []


def date_parts(uia, el) -> list[tuple[str, object]]:
    """The parts of a field of a web page for a date or a time, in the order it shows them: Y, M, D, W
    (week), h, m, s, or p for AM and PM. [] for any other control."""
    found, walker = [], uia.iuia.RawViewWalker

    def look(parent) -> None:
        part = walker.GetFirstChildElement(parent)
        while part and len(found) < 9:
            if part.CurrentControlType == 50016:  # Spinner
                p = _pattern(uia, part, RANGE)
                found.append((part, p.CurrentMinimum if p else 0, p.CurrentMaximum if p else 0))
            elif part.CurrentControlType == 50026:  # Group
                look(part)
            part = walker.GetNextSiblingElement(part)

    try:
        if el.CurrentFrameworkId != "Chrome" or el.CurrentControlType not in (50004, 50026) or takes_lines(el) \
                or _pattern(uia, el, VALUE) is None:
            return []
        look(el)
    except Exception:  # noqa: BLE001 - it has no parts
        return []
    out, dated = [], any(most > 9999 for _, _, most in found)
    for part, least, most in found:
        so_far = [k for k, _ in out]
        kind = "Y" if most > 9999 else "W" if 52 <= most <= 53 else "D" if 28 <= most <= 31 else \
            "M" if most == 12 and dated and "M" not in so_far else "h" if 11 <= most <= 24 else \
            ("s" if "m" in so_far else "m") if most == 59 else "p"
        out.append((kind, part))
    return out


def date_values(text: str, kinds: str) -> dict[str, int]:
    """What to put into the parts of such a field. {} if the text is not understood."""
    n = [int(x) for x in re.findall(r"\d+", text)]
    times = re.search(r"[:：时点]", text)
    if "Y" in kinds and len(n) > 2 and n[0] < 1000 <= n[2]:  # 12/25/2026, or 25.12.2026
        n[:3] = [n[2], *(n[:2] if n[0] <= 12 else n[1::-1])]
    if "Y" in kinds and not (n and n[0] > 999):
        kinds = "".join(k for k in kinds if k in "hms") if times else ""
    out = dict(zip((k for k in "YMWDhms" if k in kinds), n))
    if "h" in out:
        if re.search(r"下午|晚上|傍晚|p\.?m", text, re.I) and out["h"] < 12:
            out["h"] += 12
        elif re.search(r"上午|早上|凌晨|a\.?m", text, re.I) and out["h"] == 12:
            out["h"] = 0
    return out


def is_editor(uia, el) -> bool:
    """Is this an editor with formatting in a web page (a mail, a chat, notes), not a plain field? Its
    text must not be set directly: that takes the formatting away, and the page does not hear of it."""
    try:
        if el.CurrentFrameworkId != "Chrome":
            return False
        walker = uia.iuia.RawViewWalker  # a plain field shows nothing of what is in it, a date its button
        inside = walker.GetFirstChildElement(el)
        return bool(inside) and (takes_lines(el) or walker.GetLastChildElement(el).CurrentControlType != 50000)
    except Exception:  # noqa: BLE001
        return False


# Programs for talking to people, in which Enter sends the message. Those that are made like a
# browser (Feishu, Slack, Discord, the new QQ) need no place here.
CHATS = ("wechat.exe", "weixin.exe", "wxwork.exe", "dingtalk.exe", "qq.exe", "tim.exe", "telegram.exe",
         "whatsapp.exe", "line.exe")


def better_pasted(uia, top: int, text: str, item=None) -> bool:
    """Should this text be pasted into a control (or what has the focus in a window), and not typed? In a chat
    Enter would send its first line at once, in web pages Tab leaves the field, and editors for
    code indent each new line themselves."""
    if not re.search(r"[\n\t]", text.rstrip("\r\n")):
        return False
    return winapi.process_name(winapi.window_pid(top)).lower() in CHATS or item is not None and takes_lines(item.el) \
        or takes_lines(focused(uia, top))


def paste(uia, hwnd: int, text: str) -> bool:
    """Paste a text with posted keys. What the person has on the clipboard is put back."""
    el = focused(uia, winapi.top_level(hwnd))
    before = _value(uia, el)
    with clipboard.borrowed([(clipboard.TEXT, clipboard.lines(text))]):
        done, end = post_combo(hwnd, [0x11, 0x56]), time.time() + 2  # Ctrl+V
        while done and before is not None and _value(uia, el) == before and time.time() < end:
            time.sleep(0.05)
        time.sleep(0.3)
    return done


def code_editor(uia, top: int):
    """Something that reads the text of the editor with the focus, if it is one of PowerShell ISE or
    Visual Studio. In such an editor there can be places where nothing can be typed: the old lines
    of a console, for example."""
    try:
        el = focused(uia, top)
        if el.CurrentClassName != "WpfTextView":
            return None
        text = _pattern(uia, el, TEXT)
        text.DocumentRange.GetText(1)
        return lambda: text.DocumentRange.GetText(-1)
    except Exception:  # noqa: BLE001 - there is none
        return None


def has_focus(item) -> bool:
    """Is this where its program puts what is typed?"""
    try:
        return bool(item.el.CurrentHasKeyboardFocus)
    except Exception:  # noqa: BLE001
        return False


def _is_classic_edit(hwnd: int) -> bool:
    return bool(re.search(r"(^|\.)EDIT", winapi._class(hwnd).upper()))


def edit_rows(hwnd: int, text: str) -> list[tuple[str, tuple[int, int, int, int]]]:
    """The rows that a classic text box with several lines shows, and their places (left, top, width,
    height) counted from its corner."""
    if not _is_classic_edit(hwnd) or not winapi.user32.GetWindowLongW(wintypes.HWND(hwnd), -16) & 4:  # ES_MULTILINE
        return []
    first, count = _ask(hwnd, 0xCE), _ask(hwnd, 0xBA)  # EM_GETFIRSTVISIBLELINE, EM_GETLINECOUNT
    area, rows = wintypes.RECT(), []
    winapi.user32.GetClientRect(wintypes.HWND(hwnd), ctypes.byref(area))
    for n in range(first, min(count, first + 100)):
        start = _ask(hwnd, 0xBB, n)  # EM_LINEINDEX
        size = _ask(hwnd, 0xC1, start)  # EM_LINELENGTH
        if not size:
            continue
        spots = [_ask(hwnd, 0xD6, i) for i in (start, start + size - 1)]  # EM_POSFROMCHAR
        (l, t), (r, _) = [(ctypes.c_short(p & 0xFFFF).value, ctypes.c_short(p >> 16 & 0xFFFF).value) for p in spots]
        if t >= area.bottom:
            break
        rows.append((text[start:start + size], l, t, r))
    high = min((b[2] - a[2] for a, b in zip(rows, rows[1:]) if b[2] > a[2]), default=16)
    return [(s, (l, t, r - l + high // 2, high)) for s, l, t, r in rows]


def tick_boxes(hwnd: int, items: list) -> list:
    """An entry of a classic tree that has a tick box is listed as that tick box, but at the place
    of its text, where a click only chooses the entry; and its own action does nothing. So list
    both: the tick box, and the entry itself."""
    entries = []
    for i in items:
        if i.role != "CheckBox" or "SYSTREEVIEW32" not in winapi._class(tree := _child_at(hwnd, *i.center)).upper():
            continue
        l, t, _, b = i.rect
        size = (b - t) / max(_ask(tree, 0x111C), 1)  # TVM_GETITEMHEIGHT: how much the window is enlarged
        i.box = round(size * (32 if _ask(tree, 0x1108) else 14))  # TVM_GETIMAGELIST: a picture is in between
        entries.append(dataclasses.replace(i, role="TreeItem", box=0, flags=[f for f in i.flags if f not in ("on", "off", "mixed")]))
        i.rect = (l - i.box, t, l - i.box + round(14 * size), b)
        i.flags = [f for f in i.flags if f not in ("expanded", "collapsed", "selected")]
    return items + entries


# ---------------------------------------------------------------- posted messages

def closes_without_focus(hwnd: int) -> bool:
    """Is this a menu or a drop-down list, which closes when its program loses the focus?
    A dialog has a title bar and stays open."""
    if winapi._class(hwnd) in ("tooltips_class32", "SysShadow", "IME", "MSCTFIME UI"):
        return False
    l, t, r, b = winapi.window_rect(hwnd)
    if r - l < 8 or b - t < 8:
        return False
    return winapi.user32.GetWindowLongW(hwnd, -16) & 0x00C00000 != 0x00C00000  # GWL_STYLE, WS_CAPTION


# The sheet and the page of Excel, Word and WPS Office.
_OFFICE = ("EXCEL7", "_WWG")


def is_wps(hwnd: int) -> bool:
    return winapi.process_name(winapi.window_pid(hwnd)).lower() in ("wps.exe", "et.exe", "wpp.exe")


def _is_wps_page(hwnd: int) -> bool:
    """The sheet, the page or the slides of a file in WPS Office."""
    return winapi._class(hwnd).upper().startswith(_OFFICE + ("MDICLASS",)) and is_wps(hwnd)


def takes_keys(hwnd: int) -> bool:
    """Is this a kind of window that is known to react to posted keys?"""
    cls = winapi._class(hwnd)
    return cls.startswith((CHROMIUM, WPF)) or cls.upper().startswith(
        ("EDIT", "RICHEDIT", "SCINTILLA", "WINDOWSFORMS10.", "DIRECTUIHWND", "SYSLISTVIEW32", "SYSTREEVIEW32",
         "WINDOWS.UI.INPUT.INPUTSITE.", _SITE.upper(), "CONSOLEWINDOWCLASS") + _OFFICE) \
        or cls.startswith("Qt5") and is_wps(hwnd) or _is_wps_page(hwnd)


def is_wpf(hwnd: int) -> bool:
    return winapi._class(hwnd).startswith(WPF)


def beside_person(hwnd: int) -> bool:
    """Is the person in another window of the same thread? The focus this one gets would be taken
    from theirs."""
    front, thread = winapi.top_level(winapi.foreground()), winapi.user32.GetWindowThreadProcessId
    return bool(front) and front != winapi.top_level(hwnd) \
        and thread(wintypes.HWND(front), None) == thread(wintypes.HWND(hwnd), None)


def is_browser(hwnd: int) -> bool:
    """A window of a browser, or of an app that is made like one."""
    return winapi._class(hwnd).startswith(CHROMIUM) and winapi.top_level(hwnd) == hwnd and not winapi.owner(hwnd)


def browser_keys(top: int) -> int:
    """The window of a browser that takes the keys: its search bar, for example, is one of its own."""
    now = winapi.focus_in(top)
    return now if now and winapi.owner(now) == top and winapi._class(now).startswith(CHROMIUM) else top


def _tell_theirs(hwnd: int) -> None:
    """The browser tells the page of the window that was told last of the keys that go to an input method."""
    front = winapi.top_level(winapi.foreground())
    if is_browser(front) and beside_person(hwnd) and winapi.active_in(front) == front:
        winapi.tell_active(front)


_HELD = (0x10, 0x11, 0x12, 0x5B, 0x5C, 0x01, 0x02, 0x04)  # Shift, Ctrl, Alt, the Windows keys, the mouse buttons


def _belongs(hwnd: int, top: int) -> bool:
    """Is this that window, or a menu or a list that it has open?"""
    for _ in range(8):
        if not hwnd or hwnd == top:
            break
        hwnd = winapi.owner(hwnd)
    return hwnd == top != 0


def between(hwnd: int, pause: float, limit: float = 20) -> bool:
    """The person is in another window of the same thread, and that has one set of keys and one mouse for
    both: wait until they hold nothing down and have paused for so long. False if that does not come."""
    top, end = winapi.top_level(hwnd) if hwnd else 0, time.time() + limit
    while time.time() < end:
        mouse, idle = winapi.captures(hwnd), winapi.person_idle()
        theirs = mouse and not _belongs(winapi.top_level(mouse), top)  # they drag, or have a menu open
        if idle > 30 or idle >= pause and not theirs and not any(winapi.user32.GetAsyncKeyState(vk) & 0x8000 for vk in _HELD):
            return True
        time.sleep(0.02)
    return False


def _marked(hwnd: int) -> bool:
    out = ctypes.c_size_t()
    return bool(_send_timeout(hwnd, 0x0129, 0, 0, 2, 1000, ctypes.byref(out))) and bool(out.value & 1)  # WM_QUERYUISTATE


def _unmark(hwnd: int) -> None:
    if _marked(hwnd):
        _send_timeout(hwnd, 0x0128, 0x10002, 0, 2, 1000, ctypes.byref(ctypes.c_size_t()))  # UIS_CLEAR


def _taken(hwnd: int, timeout: float = 1.5) -> None:
    """Wait until a browser's window has dealt with all that was posted to it, and not a moment longer. It deals
    with that in order, so a mark is posted last: a flag that Windows keeps for each window and that browsers
    do not look at (whether to show where the focus is)."""
    _post_message(hwnd, 0x0128, 0x10001, 0)  # WM_UPDATEUISTATE: UIS_SET, UISF_HIDEFOCUS
    end = time.time() + timeout
    while not _marked(hwnd) and time.time() < end:
        time.sleep(0)


@contextlib.contextmanager
def as_active(hwnd: int):
    """For the press of a mouse button in a browser while the person is in another window of the same
    browser. Only its active window takes keys and opens lists, and with a click this one would come to
    the front to be that. So it is told that it is the active one and held back while it takes this in.
    For Windows, and for the person's window, nothing has changed."""
    if not is_browser(hwnd) or not beside_person(hwnd):
        yield
        return
    _unmark(hwnd)
    with held_back(hwnd):
        winapi.tell_active(hwnd)
        yield
        _taken(hwnd)  # not for longer: a list that opens now asks Windows for the window it belongs to
    _unmark(hwnd)
    _tell_theirs(hwnd)


def focus_page(uia, hwnd: int) -> None:
    """Give the page in a browser's window the keys, if nothing in it has been clicked."""
    if not beside_person(hwnd):
        if browser_keys(hwnd) == hwnd:
            _focus_inside(hwnd)
        return
    page = focused(uia, hwnd)
    if page is None or _is_omnibox(page):
        with contextlib.suppress(Exception):
            page = uia.iuia.ElementFromHandle(hwnd).FindFirst(4, uia.iuia.CreatePropertyCondition(30003, 50030)) or None
    if page is not None:
        _unmark(hwnd)
        with held_back(hwnd), contextlib.suppress(Exception):
            winapi.tell_active(hwnd)
            _pattern(uia, page, LEGACY).Select(1)  # SELFLAG_TAKEFOCUS. With SetFocus the window would come to the front.
            _taken(hwnd)
        _unmark(hwnd)
        _tell_theirs(hwnd)


def wps_page(hwnd: int) -> int:
    """The sheet or page in front in a window of WPS Office, 0 if it shows something else."""
    if not is_wps(hwnd):
        return 0
    page = next((h for h in winapi.children(hwnd) if _is_wps_page(h)), 0)
    if page:
        l, t, r, b = winapi.window_rect(page)
        page = page if _child_at(hwnd, (l + r) // 2, (t + b) // 2) == page else 0  # or another tab covers it
    return page


_woken: set[int] = set()


def _focus_inside(hwnd: int) -> None:
    """Make this the window that has the focus within its own program. The window the person
    works in stays the active one."""
    u, me = winapi.user32, winapi.kernel32.GetCurrentThreadId()
    thread = u.GetWindowThreadProcessId(wintypes.HWND(hwnd), None)
    if winapi.focus_in(hwnd) != hwnd and _answers(hwnd) and u.AttachThreadInput(me, thread, True):
        winapi.lock_front(True, "focus")  # or else the whole window may come to the front
        try:
            u.SetFocus(wintypes.HWND(hwnd))
        finally:
            u.AttachThreadInput(me, thread, False)
            winapi.lock_front(False, "focus")


def wake(hwnd: int) -> None:
    """The file list of a folder window that never was the active one ignores keys (F2, Delete,
    Ctrl+C), WPS Office ignores shortcuts while it is not active, and Tk and WPF programs ignore
    all keys. They take them after they have been told that they got the focus."""
    if winapi._class(hwnd) == "DirectUIHWND" and hwnd not in _woken:
        _woken.add(hwnd)
        if winapi.focus_in(winapi.top_level(hwnd)):
            return
    elif is_wpf(hwnd):
        _focus_inside(hwnd)
        return
    elif _is_wps_page(hwnd):
        _focus_inside(hwnd)
    elif winapi._class(hwnd) == "TkChild":
        hwnd = winapi.top_level(hwnd)
    else:
        return
    winapi.user32.PostMessageW(wintypes.HWND(hwnd), 0x0007, 0, 0)  # WM_SETFOCUS
    _handled(hwnd)
    time.sleep(0.05)


@contextlib.contextmanager
def awake(hwnd: int):
    """Have a window take keys. If the person is working in another window of the same program,
    that one gets its focus back afterwards."""
    theirs = winapi.focus_in(winapi.foreground())
    wake(hwnd)
    try:
        yield
    finally:
        if theirs and theirs != hwnd and winapi.window_pid(theirs) == winapi.window_pid(hwnd) and is_wps(hwnd):
            _focus_inside(theirs)
            winapi.user32.PostMessageW(wintypes.HWND(theirs), 0x0007, 0, 0)


WINUI_MENU = "Microsoft.UI.Content.PopupWindowSiteBridge"


def close_menus(uia, top: int) -> bool:
    """Close menus that are open and ignore a posted Escape key."""
    menus = [h for h in winapi.popups(top) if winapi._class(h) == WINUI_MENU]
    if menus and is_text(focused(uia, top)):  # not a menu then: Paint, for example, shows a bar with fonts
        return False
    for h in menus:
        winapi.user32.PostMessageW(wintypes.HWND(h), 0x0010, 0, 0)  # WM_CLOSE
    return bool(menus)


def editors(hwnd: int) -> list[int]:
    """The classic text boxes of a window that can be typed into."""
    return [h for h in winapi.children(hwnd)
            if any(k in winapi._class(h).upper() for k in ("EDIT", "SCINTILLA") + _OFFICE)
            and winapi.user32.IsWindowEnabled(h) and not winapi.user32.GetWindowLongW(h, -16) & 0x0800]  # ES_READONLY


def focused(uia, top: int):
    """The control of this window that has its focus, also while the window is not active."""
    try:
        return uia.iuia.ElementFromHandle(top).FindFirst(4, uia.iuia.CreatePropertyCondition(P_FOCUS, True)) or None
    except Exception:  # noqa: BLE001
        return None


def is_text(el) -> bool:
    """Is this control a text field?"""
    try:
        return el is not None and (el.CurrentControlType in (50004, 50003) or takes_lines(el))  # Edit, ComboBox
    except Exception:  # noqa: BLE001
        return False


def takes_shortcuts(hwnd: int) -> bool:
    """Do posted combinations with Ctrl or Shift work here as well? Not in a classic console;
    not known for Microsoft Office."""
    return is_wps(hwnd) or not winapi._class(hwnd).upper().startswith(_OFFICE + ("CONSOLEWINDOWCLASS",))


def hides_text(uia, top: int, hwnd: int) -> bool:
    """Would keys posted to this window land in a password field?"""
    if is_site(hwnd):  # there is no telling which of its boxes has the focus
        with contextlib.suppress(Exception):
            return bool(uia.iuia.ElementFromHandle(hwnd).FindFirst(4, uia.iuia.CreatePropertyCondition(P_PASSWORD, True)))
        return False
    if hwnd != top and not winapi._class(hwnd).startswith(CHROMIUM):
        return "EDIT" in winapi._class(hwnd).upper() and bool(winapi.user32.GetWindowLongW(hwnd, -16) & 0x20)  # ES_PASSWORD
    try:
        e = focused(uia, top)
        return e is not None and bool(e.CurrentIsPassword)
    except Exception:  # noqa: BLE001
        return False


# Standard controls of Windows. To choose an entry of the lists through UI Automation is not the
# same as a click: some programs do not hear of it, and Shift+Down then starts from the entry
# that was clicked before, so that it selects quite other files than one would think.
_LISTS = ("LISTBOX", "COMBOLBOX", "SYSTABCONTROL32", "SYSLISTVIEW32", "SYSTREEVIEW32")
_STANDARD = _LISTS + ("SYSHEADER32", "TOOLBARWINDOW32") + _OFFICE


def is_file_list(hwnd: int, x: int, y: int) -> bool:
    """Is this the file list of a folder window or of a file dialog?"""
    h = _child_at(hwnd, x, y)
    return winapi._class(h) == "DirectUIHWND" \
        and winapi._class(winapi.user32.GetAncestor(wintypes.HWND(h), 1) or 0) == "SHELLDLL_DefView"


def in_address(uia, top: int) -> bool:
    """Has the address bar of a browser the focus?"""
    return is_browser(top) and _is_omnibox(focused(uia, top))


def web_view(hwnd: int, x: int, y: int) -> int:
    """The window that takes the input for the web page at this point, 0 if there is none: a browser's
    own window, or a child window of a program that shows a page."""
    if winapi._class(hwnd).startswith(CHROMIUM):
        return hwnd
    h = _child_at(hwnd, x, y)
    while h and h != hwnd and not winapi._class(h).startswith(CHROMIUM):
        h = winapi.user32.GetAncestor(wintypes.HWND(h), 1) or 0  # GA_PARENT
    return h if h != hwnd else 0


def takes_drags(hwnd: int, x: int, y: int) -> bool:
    """Is there a kind of window at this point that is known to follow a posted drag?"""
    h = _child_at(hwnd, x, y)
    return is_wpf(h) and not beside_person(h) or not is_wpf(h) and (
        winapi._class(hwnd).startswith((WINFORMS, TK, PAINT)) or is_wps(h) or bool(web_view(hwnd, x, y))
        or winapi._class(hwnd) != EXPLORER and bool(island(hwnd, x, y)))


def takes_messages(hwnd: int, x: int, y: int) -> bool:
    """Is there a kind of window at this point that is known to react to posted clicks?"""
    return takes_drags(hwnd, x, y) or winapi._class(_child_at(hwnd, x, y)).upper() in _STANDARD \
        or is_file_list(hwnd, x, y)


def better_clicked(hwnd: int, x: int, y: int) -> bool:
    """Is a posted click the way to choose something here, not UI Automation?"""
    cls = winapi._class(_target(hwnd, x, y)).upper()
    return any(k in cls for k in _LISTS) or is_file_list(hwnd, x, y)


def _child_at(hwnd: int, x: int, y: int) -> int:
    """The innermost visible child window at a screen point, whatever covers it. (Windows' own
    ChildWindowFromPointEx finds nothing in a window that lets the mouse pass through.)"""
    u = winapi.user32
    while True:
        child, found, frame = u.GetWindow(wintypes.HWND(hwnd), 5), 0, 0  # GW_CHILD
        while child and not found:
            if u.IsWindowVisible(child) and u.IsWindowEnabled(child):
                l, t, r, b = winapi.window_rect(child)
                if l <= x < r and t <= y < b:
                    group = winapi._class(child) == "Button" and u.GetWindowLongW(child, -16) & 0xF == 7  # BS_GROUPBOX
                    if group or u.GetWindowLongW(child, -20) & 0x20:  # WS_EX_TRANSPARENT
                        frame = frame or child
                    else:
                        found = child
            child = u.GetWindow(wintypes.HWND(child), 2)  # GW_HWNDNEXT
        if not (found or frame):
            return hwnd
        hwnd = found or frame


_BRIDGE, _SITE = "Microsoft.UI.Content.DesktopChildSiteBridge", "InputSiteWindowClass"
EXPLORER = "CabinetWClass"
_BOXES = {"PART_AutoSuggestBox": 0x4C, "FileExplorerSearchBox": 0x45}  # address bar: Ctrl+L, search box: Ctrl+E


def is_site(hwnd: int) -> bool:
    return winapi._class(hwnd) == _SITE


def island(hwnd: int, x: int, y: int) -> int:
    """The window that takes the keys for a part of a program that is made with WinUI 3, such as the upper
    part of File Explorer. 0 if there is none at this point."""
    h = _child_at(hwnd, x, y)
    return winapi.user32.FindWindowExW(wintypes.HWND(h), None, _SITE, None) or 0 if winapi._class(h) == _BRIDGE else 0


def _box_of(uia, top: int, item) -> str:
    if winapi._class(top) != EXPLORER or item is None:
        return ""
    try:
        name = uia.iuia.RawViewWalker.GetParentElement(getattr(item.el, "el", item.el)).CurrentAutomationId
        return name if name in _BOXES else ""
    except Exception:  # noqa: BLE001 - recognized text only, or it is gone
        return ""


def is_address(uia, top: int, item) -> bool:
    """Is this the address bar of File Explorer or of a browser? What is typed there takes the place of
    what it shows."""
    return item is not None and is_browser(top) and _is_omnibox(getattr(item.el, "el", item.el)) \
        or _box_of(uia, top, item) == "PART_AutoSuggestBox"


def _is_omnibox(el) -> bool:
    try:
        return el is not None and el.CurrentClassName == "OmniboxViewViews"
    except Exception:  # noqa: BLE001 - recognized text only, or it is gone
        return False


def file_list(hwnd: int) -> int:
    """The list of files in a window of File Explorer."""
    return next((h for h in winapi.children(hwnd) if winapi._class(h) == "DirectUIHWND" and winapi.user32.IsWindowVisible(h)
                 and winapi._class(winapi.user32.GetAncestor(wintypes.HWND(h), 1) or 0) == "SHELLDLL_DefView"), 0)


def into_island(uia, top: int, site: int, item) -> bool:
    """Give a text box of such a part the focus within its program."""
    box = _box_of(uia, top, item)
    if box:  # a posted click does nothing there, but Explorer has keys for both
        post_combo(winapi.focus_in(top) or file_list(top), [0x11, _BOXES[box]])
        time.sleep(0.15)
        return winapi.focus_in(top) == site
    post_click(top, *item.center, "left", 1)
    end = time.time() + 0.7
    while not has_focus(item) and time.time() < end:
        time.sleep(0.03)
    return has_focus(item)


def paint_site(hwnd: int) -> int:
    """The window without a size on which the Paint of Windows 11 takes its input."""
    find, child = winapi.user32.FindWindowExW, 0
    while child := find(wintypes.HWND(hwnd), wintypes.HWND(child), _BRIDGE, None):
        if site := find(wintypes.HWND(child), None, _SITE, None):
            return site
    return 0


def _post(hwnd: int, msg: int, wparam: int, x: int, y: int, screen: bool = False) -> None:
    pt = wintypes.POINT(x, y)
    if not screen:
        winapi.user32.ScreenToClient(wintypes.HWND(hwnd), ctypes.byref(pt))
        if winapi._class(hwnd) == _SITE:  # it counts in pixels of a screen without scaling
            scale = (winapi.user32.GetDpiForWindow(wintypes.HWND(hwnd)) or 96) / 96
            pt.x, pt.y = round(pt.x / scale), round(pt.y / scale)
    winapi.user32.PostMessageW(wintypes.HWND(hwnd), msg, wintypes.WPARAM(wparam),
                               wintypes.LPARAM(((pt.y & 0xFFFF) << 16) | (pt.x & 0xFFFF)))


def _target(hwnd: int, x: int, y: int) -> int:
    # Chromium takes input on its main window; its child window only draws.
    return web_view(hwnd, x, y) or winapi._class(hwnd) == PAINT and paint_site(hwnd) or island(hwnd, x, y) \
        or _child_at(hwnd, x, y)


@contextlib.contextmanager
def _joined(hwnd: int):
    """Share the state of the keys with a window's thread: what is set here, GetKeyState tells it."""
    u, me = winapi.user32, winapi.kernel32.GetCurrentThreadId()
    thread = u.GetWindowThreadProcessId(wintypes.HWND(hwnd), None)
    joined = bool(u.AttachThreadInput(me, thread, True))
    try:
        yield joined
    finally:
        if joined:
            u.AttachThreadInput(me, thread, False)


def _hold(vk: int, down: bool) -> None:
    """Have a joined thread believe that a key or a mouse button is held down."""
    keys = (ctypes.c_ubyte * 256)()
    winapi.user32.GetKeyboardState(keys)
    keys[vk] = 0x80 if down else 0
    winapi.user32.SetKeyboardState(keys)


def rest(hwnd: int, x: int, y: int) -> None:
    """Have the mouse rest at a point of a browser's window, as far as the browser knows: a menu that
    opens under it stays open. The browser asks Windows to be told when the mouse leaves, and as the
    real one is not there, it would hear of that at once. But it does not ask while it has the capture.
    A person who uses another window of the same browser would lose the mouse to this one meanwhile."""
    shared = beside_person(hwnd) and winapi.person_idle() < 1
    with contextlib.nullcontext() if shared or winapi.captures(hwnd) or winapi.owner(hwnd) else _joined(hwnd) as joined:
        if joined:
            winapi.user32.SetCapture(wintypes.HWND(hwnd))
        _post(hwnd, 0x200, 0, x, y)  # WM_MOUSEMOVE
        _handled(hwnd)
        if joined:
            winapi.user32.ReleaseCapture()


def _approach(hwnd: int, h: int, x: int, y: int) -> None:
    """Move the mouse there, as far as the window is concerned."""
    if winapi._class(h).startswith(CHROMIUM):
        return rest(h, x, y)
    if winapi._class(hwnd) == PAINT:  # unless it sees the mouse leave what was clicked last, it loses the next stroke
        for dx in (-3, 0):
            _post(h, 0x200, 0, x + dx, y)
            time.sleep(0.15)
    _post(h, 0x200, 0, x, y)  # WM_MOUSEMOVE


_DOWN = {"left": (0x201, 0x202, 0x203, 1), "right": (0x204, 0x205, 0x206, 2), "middle": (0x207, 0x208, 0x209, 16)}


# A WPF program does not believe every mouse message: unless its window has the capture, it asks
# Windows whether the real mouse is over it. And whenever its picture changes, it looks up anew
# what is under the mouse, through Windows again, which finds the window that covers it. So a
# press has to follow at once on the movement to its place, and so has the release.

def is_popup(hwnd: int) -> bool:
    """A menu, a list or a panel of a WPF program: a window that never becomes the active one."""
    return is_wpf(hwnd) and bool(winapi.user32.GetWindowLongW(wintypes.HWND(hwnd), -20) & 0x08000000)  # WS_EX_NOACTIVATE


@contextlib.contextmanager
def _mouse_in(h: int):
    """Work with the mouse in a WPF window. Yields the window that gets the messages, 0 if none does."""
    popup = is_popup(h)
    # An open menu or list gets all mouse input itself, often through the main window.
    to = popup and winapi.captures(h) or h
    winapi.lock_front(True, "mouse")
    try:
        if not popup:
            _focus_inside(h)
        with _joined(h) as joined:
            if not popup and winapi.popups(h):  # a click elsewhere would only close them
                winapi.user32.ReleaseCapture()
                _handled(h)
                time.sleep(0.1)
            yield to if joined else 0
    finally:
        winapi.lock_front(False, "mouse")


def _lead(h: int, x: int, y: int) -> None:
    """Have a WPF window (its thread is joined) believe that the mouse is coming to this point."""
    if winapi.captures(h) != h:
        winapi.user32.SetCapture(wintypes.HWND(h))
    _post(h, 0x200, 0, x - 3, y)
    _handled(h)


def _let_go(h: int, wait: float = 0) -> None:
    """Give the capture up, unless a menu or a list has opened, which would close again."""
    end = time.time() + wait
    while not (found := winapi.popups(h)) and time.time() < end:
        time.sleep(0.01)
    if not found and winapi.captures(h) == h:
        winapi.user32.ReleaseCapture()
        _handled(h)


def _click_wpf(h: int, x: int, y: int, button: str, clicks: int) -> None:
    down, up, double, held = _DOWN[button]
    vk = {"left": 0x01, "right": 0x02, "middle": 0x04}[button]
    with _mouse_in(h) as h:
        theirs = winapi.captures(h) == h
        for n in range(clicks if h else 0):
            _lead(h, x, y)
            _hold(vk, True)
            _post(h, 0x200, 0, x, y)
            _post(h, double if n % 2 else down, held, x, y)
            if button == "right":  # its menu opens only if the button is up by then
                _handled(h)
                _hold(vk, False)
                _post(h, up, 0, x + 1, y)
            else:
                _post(h, up, 0, x, y)
            _handled(h)
            _hold(vk, False)
        if h and not theirs:
            _let_go(h, 0.3 if button == "right" else 0)


def post_click(hwnd: int, x: int, y: int, button: str, clicks: int) -> None:
    down, up, double, held = _DOWN[button]
    h = _target(hwnd, x, y)
    if is_wpf(h):
        return _click_wpf(h, x, y, button, clicks)
    _approach(hwnd, h, x, y)
    if winapi._class(hwnd) == TK:  # it asks Windows whether the button is down
        vk = {"left": 0x01, "right": 0x02, "middle": 0x04}[button]
        with _joined(h):
            for n in range(clicks):
                for msg, pressed in ((double if n == 1 else down, True), (up, False)):
                    _handled(h)
                    _hold(vk, pressed)
                    _post(h, msg, held * pressed, x, y)
            _handled(h)
        return
    for n in range(clicks):
        with as_active(h):
            _post(h, double if n == 1 else down, held, x, y)
        _post(h, up, 0, x, y)
    if winapi._class(hwnd) == EXPLORER and is_site(winapi.focus_in(hwnd)) and takes_keys(h):
        _handled(h)
        _focus_inside(h)  # the list of files does not take the focus from the search box by itself


def _drag_and_drop(hwnd: int, wait: float) -> bool:
    """Has the program started the drag and drop of Windows (files, cards of a web page, selected
    text)? That follows the real mouse and would drop the thing into whatever is there: call it off."""
    end = time.time() + wait
    while True:
        capture = winapi.captures(hwnd)
        if capture and winapi._class(capture) == "CLIPBRDWNDCLASS":
            for msg, bits in ((0x100, 0x00010001), (0x101, 0xC0010001 - (1 << 32))):  # Escape
                _post_message(capture, msg, 0x1B, bits)
            for _ in range(200):
                if winapi.captures(hwnd) != capture:
                    break
                time.sleep(0.01)
            return True
        if time.time() >= end:
            return False
        time.sleep(0.001)


def post_drag(hwnd: int, x1: int, y1: int, x2: int, y2: int) -> bool:
    """Drag within a window. False if that takes the real mouse; nothing has happened then."""
    down, up, _, held = _DOWN["left"]
    h = _target(hwnd, x1, y1)
    steps = max(12, min(40, max(abs(x2 - x1), abs(y2 - y1)) // 12))
    wpf = is_wpf(h)
    with _mouse_in(h) if wpf else _joined(h) as joined:
        if not joined or not _answers(h):
            return False
        h, theirs = joined if wpf else h, wpf and winapi.captures(joined) == joined
        if wpf:
            _lead(h, x1, y1)
        else:
            _approach(hwnd, h, x1, y1)
            _handled(h)
        _hold(0x01, True)
        try:
            if wpf:
                _post(h, 0x200, 0, x1, y1)
            with as_active(h):
                _post(h, down, held, x1, y1)
            _handled(h)
            for i in range(1, steps if wpf else steps + 1):
                _post(h, 0x200, held, round(x1 + (x2 - x1) * i / steps), round(y1 + (y2 - y1) * i / steps))
                if _drag_and_drop(h, 0.015):
                    return False
            if _drag_and_drop(h, 0.1):
                return False
            _handled(h)
            if wpf:
                _post(h, 0x200, held, x2, y2)
                _post(h, up, 0, x2, y2)
                _handled(h)
        finally:
            _hold(0x01, False)
            if wpf and not theirs:
                _let_go(h)
        if not wpf:
            _post(h, up, 0, x2, y2)
            _handled(h)
    return True


def post_scroll(hwnd: int, x: int, y: int, direction: str, amount: int) -> None:
    msg = 0x20A if direction in ("up", "down") else 0x20E  # WM_MOUSEWHEEL, WM_MOUSEHWHEEL
    delta = 120 if direction in ("up", "right") else -120
    h = _target(hwnd, x, y)
    wpf = is_wpf(h)
    with _mouse_in(h) if wpf else contextlib.nullcontext(h) as h:
        if not h:
            return
        theirs = wpf and winapi.captures(h) == h
        if wpf:
            _lead(h, x, y)
            _post(h, 0x200, 0, x, y)
        for _ in range(max(1, min(int(amount), 50))):
            _post(h, msg, (delta & 0xFFFF) << 16, x, y, screen=True)
        if wpf:
            _handled(h)
        if wpf and not theirs:
            _let_go(h)


# ---------------------------------------------------------------- posted keys
#
# Key messages reach a window that does not have the focus. What they lack is the state of
# Ctrl, Shift and Alt: programs ask Windows for it (GetKeyState), and Windows answers from the
# table of the thread's own input queue. So that table is set for the moment of the key press,
# for that thread alone. The person's keyboard and the active window are not involved.

_post_message = winapi.user32.PostMessageW
_post_message.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
_send_timeout = winapi.user32.SendMessageTimeoutW
_send_timeout.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM, wintypes.UINT,
                          wintypes.UINT, ctypes.c_void_p)
_MODIFIERS = (0x10, 0x11, 0x12)  # Shift, Ctrl, Alt
_LEFT = {0x10: 0xA0, 0x11: 0xA2, 0x12: 0xA4}


def _answers(hwnd: int, timeout: int = 1500) -> bool:
    """Wait until the window's thread takes messages again. False if it hangs."""
    out = ctypes.c_size_t()
    return bool(_send_timeout(hwnd, 0, 0, 0, 2, timeout, ctypes.byref(out)))


def _handled(hwnd: int) -> None:
    # A sent message overtakes posted ones, so the first answer only shows that the thread is
    # about to take the key, the second one that it is done with it.
    _answers(hwnd)
    time.sleep(0.02)
    _answers(hwnd)


_restless: dict[int, float] = {}  # programs that did not come to rest, and when


def at_rest(hwnd: int) -> None:
    """Wait until a program has finished what the letters typed last set off, for example looking for
    suggestions. PowerShell ISE hangs for good if a key such as Enter arrives in the middle of that."""
    k, pid = winapi.kernel32, winapi.window_pid(hwnd)
    end = time.time() + (0.3 if time.time() - _restless.get(pid, 0) < 60 else 1.5)
    process = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    cycles, last, quiet = ctypes.c_ulonglong(), None, 0
    while quiet < 3 and time.time() < end:
        known = process and k.QueryProcessCycleTime(wintypes.HANDLE(process), ctypes.byref(cycles))
        quiet = quiet + 1 if known and last is not None and cycles.value - last < 3_000_000 else 0  # about 1 ms of work
        last = cycles.value
        time.sleep(0.015)
    if process:
        k.CloseHandle(wintypes.HANDLE(process))
    if quiet < 3:
        _restless[pid] = time.time()


def post_combo(hwnd: int, vks: list[int]) -> bool:
    """Press a key combination in one window. False if the window does not answer."""
    u, k = winapi.user32, winapi.kernel32
    if not _answers(hwnd):
        return False
    if is_wpf(hwnd):
        at_rest(hwnd)
    thread, me = u.GetWindowThreadProcessId(wintypes.HWND(hwnd), None), k.GetCurrentThreadId()
    mods = [v for v in vks if v in _MODIFIERS]
    alt = 0x12 in mods and 0x11 not in mods
    attached = False
    before = (ctypes.c_ubyte * 256)()
    # Is the person in this program? Then what is held down here is held down for their keys as well.
    shared = u.GetWindowThreadProcessId(wintypes.HWND(winapi.foreground()), None) == thread
    if shared and not between(hwnd, 0.5 if mods else 0):
        return False
    shared = shared and winapi._class(hwnd).startswith(CHROMIUM)
    if shared:
        _unmark(hwnd)
    if mods:
        attached = bool(u.AttachThreadInput(me, thread, True))
        if not attached:
            return False
    try:
        if mods:
            u.GetKeyboardState(before)
            down = (ctypes.c_ubyte * 256)(*before)
            for v in mods:
                down[v] = down[_LEFT[v]] = 0x80
            u.SetKeyboardState(down)
        for v in vks:
            scan = u.MapVirtualKeyW(v, 0) << 16 | ((1 << 24) if v in winapi._EXTENDED else 0)
            _post_message(hwnd, 0x104 if alt else 0x100, v, 1 | scan | ((1 << 29) if alt else 0))  # WM_(SYS)KEYDOWN
        if shared:
            _taken(hwnd)
            if attached:
                u.SetKeyboardState(before)
        else:
            _handled(hwnd)
        for v in reversed(vks):
            scan = u.MapVirtualKeyW(v, 0) << 16 | ((1 << 24) if v in winapi._EXTENDED else 0)
            _post_message(hwnd, 0x101, v, (1 | scan | 0xC0000000) - (1 << 32))  # WM_KEYUP
        _handled(hwnd)
        for _ in range(4 if is_wpf(hwnd) else 0):  # after a key that did something it ignores letters for a moment
            time.sleep(0.015)
            _answers(hwnd)
    finally:
        if attached:
            if not shared:
                u.SetKeyboardState(before)
            u.AttachThreadInput(me, thread, False)
        if shared:
            _unmark(hwnd)
    return True


def is_edit(hwnd: int) -> bool:
    return any(k in winapi._class(hwnd).upper() for k in ("EDIT", "SCINTILLA"))


def mark(hwnd: int, whole: bool) -> bool:
    """In a classic text box: select all of the text, or go to its end. False if it is none."""
    if "EDIT" not in winapi._class(hwnd).upper():
        return False
    end = _ask(hwnd, 0x000E)  # WM_GETTEXTLENGTH
    _ask(hwnd, 0x00B1, 0 if whole else end, -1 if whole else end)  # EM_SETSEL
    return True


def value_of(uia, item) -> str | None:
    """What a field holds now."""
    return _value(uia, item.el)


def _value(uia, el) -> str | None:
    try:
        return _pattern(uia, el, VALUE).CurrentValue or ""
    except Exception:  # noqa: BLE001
        return None


def post_text(hwnd: int, text: str) -> bool:
    """Type text into one window; a line break is the Enter key, a tab the Tab key."""
    # Windows Terminal takes the second of two equal letters for a key held down, unless it
    # hears of the first one's release.
    released = winapi._class(hwnd).startswith("Windows.UI.Input.InputSite.")
    if not _answers(hwnd):
        return False
    if text[:1].isprintable() and winapi._class(hwnd).startswith(WINFORMS) and not is_edit(hwnd):
        # A table opens the text box of a cell when a key goes down, not when a letter arrives.
        # VK_PACKET stands for any letter.
        _post_message(hwnd, 0x100, 0xE7, 1)  # WM_KEYDOWN
        _handled(hwnd)
        now = winapi.focus_in(hwnd)
        if now and winapi.top_level(now) == winapi.top_level(hwnd):
            hwnd = now
    for part in re.split(r"([\n\t])", text.replace("\r\n", "\n").replace("\r", "\n")):
        if part in ("\n", "\t"):
            if not post_combo(hwnd, [0x0D if part == "\n" else 0x09]):
                return False
            continue
        data = part.encode("utf-16-le")
        for i in range(0, len(data), 2):
            if i % 200 == 0 and beside_person(hwnd):  # a browser drops a letter if Ctrl is held down
                between(hwnd, 0)
            unit = data[i] | data[i + 1] << 8
            _post_message(hwnd, 0x102, unit, 1)  # WM_CHAR
            if released and not 0xD800 <= unit < 0xDC00:
                _post_message(hwnd, 0x101, 0xE7, 0xC0000001 - (1 << 32))  # WM_KEYUP, VK_PACKET
            if i % 200 == 198:  # a message queue holds 10,000 messages
                _handled(hwnd)
    _handled(hwnd)
    return True
