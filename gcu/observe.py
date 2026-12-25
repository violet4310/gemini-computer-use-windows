"""Turn the screen into text a model can act on.

Two sources are combined:
  - UI Automation: the window's controls (buttons, fields, menu items ...)
    with their names, values, states and positions.
  - Windows OCR: text drawn on screen that UI Automation does not expose
    (web pages, Electron apps, images, canvases).

Every item gets a number. Action tools accept "[n]" and click its centre.
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import difflib
import math
import re
import time
import unicodedata
from dataclasses import dataclass, field

from . import background, menus, reading, winapi  # (winapi sets DPI awareness first)
from PIL import Image, ImageGrab

import comtypes
import comtypes.client

# ---------------------------------------------------------------- data


@dataclass
class Item:
    id: int
    kind: str  # "ui" or "text"
    role: str
    name: str
    rect: tuple[int, int, int, int]
    value: str = ""
    flags: list[str] = field(default_factory=list)
    hwnd: int = 0
    words: list[tuple[str, tuple[int, int, int, int]]] = field(default_factory=list)
    el: object = field(default=None, repr=False, compare=False)  # its UI Automation element
    box: int = 0  # the tick box of an entry of a tree is this wide and stands left of the element
    label: object = field(default=None, repr=False, compare=False)  # its text, if a click must go there

    @property
    def center(self) -> tuple[int, int]:
        l, t, r, b = self.rect
        return (l + r) // 2, (t + b) // 2


@dataclass
class Snapshot:
    taken: float
    window: winapi.WindowInfo | None
    region: tuple[int, int, int, int]
    items: list[Item]
    windows: list[winapi.WindowInfo]
    notes: list[str] = field(default_factory=list)


# ---------------------------------------------------------------- UI Automation

CT = {
    50000: "Button", 50001: "Calendar", 50002: "CheckBox", 50003: "ComboBox", 50004: "Edit",
    50005: "Link", 50006: "Image", 50007: "ListItem", 50008: "List", 50009: "Menu",
    50010: "MenuBar", 50011: "MenuItem", 50012: "ProgressBar", 50013: "RadioButton",
    50014: "ScrollBar", 50015: "Slider", 50016: "Spinner", 50017: "StatusBar", 50018: "Tab",
    50019: "TabItem", 50020: "Text", 50021: "ToolBar", 50022: "ToolTip", 50023: "Tree",
    50024: "TreeItem", 50025: "Custom", 50026: "Group", 50027: "Thumb", 50028: "DataGrid",
    50029: "DataItem", 50030: "Document", 50031: "SplitButton", 50032: "Window", 50033: "Pane",
    50034: "Header", 50035: "HeaderItem", 50036: "Table", 50037: "TitleBar", 50038: "Separator",
    50039: "SemanticZoom", 50040: "AppBar",
}
INTERACTIVE = {
    "Button", "CheckBox", "ComboBox", "Edit", "Link", "ListItem", "MenuItem", "RadioButton",
    "Slider", "Spinner", "TabItem", "TreeItem", "DataItem", "SplitButton", "HeaderItem", "Document",
}
LABELS = {"Text", "StatusBar", "ProgressBar", "Image"}
HOLDERS = {"Pane", "Group", "Table", "DataGrid", "List", "Tree", "Tab", "Custom", "Calendar", "ToolBar", "MenuBar", "Header", "Menu"}
NAMELESS_OK = {"Edit", "Document", "ComboBox", "Slider"}
UNLABELED = "unlabeled"  # a control without a name, such as a button that only shows a picture
MOST_UNLABELED = 40
MOST_ROWS = 100  # of one text box
LISTED = "its lines are listed as text"

P_NAME, P_TYPE, P_RECT, P_OFFSCREEN, P_ENABLED = 30005, 30003, 30001, 30022, 30010
P_FOCUS, P_FOCUSABLE, P_PASSWORD, P_CONTROL = 30008, 30009, 30019, 30017
P_VALUE, P_TOGGLE, P_SELECTED, P_EXPAND = 30045, 30086, 30079, 30070
P_HAS_TOGGLE, P_HAS_EXPAND, P_HAS_SELITEM, P_HAS_TEXT = 30041, 30028, 30036, 30040
P_HELP, P_ID, P_HAS_RANGE, P_RANGE, P_LEAST, P_MOST = 30013, 30011, 30033, 30047, 30049, 30050
P_WINDOW, P_CAN_SCROLL = 30020, 30034
PROPS = (P_NAME, P_TYPE, P_RECT, P_OFFSCREEN, P_ENABLED, P_FOCUS, P_FOCUSABLE, P_PASSWORD, P_VALUE, P_TOGGLE,
         P_SELECTED, P_EXPAND, P_HAS_TOGGLE, P_HAS_EXPAND, P_HAS_SELITEM, P_HELP, P_ID, P_HAS_RANGE, P_RANGE,
         P_LEAST, P_MOST, P_WINDOW)
OWN_WINDOW = ("ComboBox", "MenuItem", "Menu")  # what they contain shows up in a window of its own


class Rect:
    __slots__ = ("left", "top", "right", "bottom")

    def __init__(self, left, top, right, bottom):
        self.left, self.top, self.right, self.bottom = left, top, right, bottom


class Snap:
    """Plain copies of an element's cached properties. While Gemini's (Electron) window
    redraws, its elements go stale and even cached reads can fail (COMError 0x80040201);
    copies taken right after the fetch never touch COM again. Everything else (patterns,
    live properties) is passed on to the element itself, `el`."""

    def __init__(self, el, props=("CachedName", "CachedControlType", "CachedBoundingRectangle")):
        object.__setattr__(self, "el", el)
        for p in props:
            v = getattr(el, p)
            if p == "CachedBoundingRectangle":
                v = Rect(v.left, v.top, v.right, v.bottom)
            object.__setattr__(self, p, v)

    def __getattr__(self, name):
        return getattr(self.el, name)


def raw(e):
    """The COM element behind a Snap (or the element itself)."""
    return getattr(e, "el", e) if isinstance(e, Snap) else e


class UIA:
    """UI Automation client. Create and use it on one thread only."""

    def __init__(self):
        self.mod = comtypes.client.GetModule("UIAutomationCore.dll")
        self.iuia = comtypes.client.CreateObject(self.mod.CUIAutomation8, interface=self.mod.IUIAutomation2)
        # By default every action on a control first gives it the focus, which brings its
        # window to the front. Off: controls can be operated in the background.
        self.iuia.AutoSetFocus = False
        cr = self.iuia.CreateCacheRequest()
        for p in PROPS:
            cr.AddProperty(p)
        self.cache = cr
        self.cond = self.iuia.CreateAndCondition(
            self.iuia.CreatePropertyCondition(P_OFFSCREEN, False),
            self.iuia.CreatePropertyCondition(P_CONTROL, True),
        )
        self.tree = cr.Clone()  # all of a window at once, with what belongs to what
        self.tree.AddProperty(P_CAN_SCROLL)
        self.tree.TreeScope = 7  # TreeScope_Subtree
        self.tree_up = self.iuia.CreateCacheRequest()
        for p in (P_TYPE, P_RECT, P_WINDOW, P_CAN_SCROLL):
            self.tree_up.AddProperty(p)
        self.raw = self.tree_up.Clone()  # browsers do not count the scrolled parts of a page as controls
        self.raw.TreeFilter = self.iuia.RawViewCondition
        self.scrolls = self.iuia.CreatePropertyCondition(P_CAN_SCROLL, True)

    def _in_sight(self, root, bounds: tuple[int, int, int, int], limit: int) -> list:
        """The elements of a WPF window, each with the part of it that can be seen. Such a program
        lists what was scrolled out of sight as well, at places where quite other things are."""
        out = []

        def visit(parent, area) -> None:
            kids = parent.GetCachedChildren()
            kids = [kids.GetElement(i) for i in range(kids.Length)] if kids else []
            head = next((k.CachedBoundingRectangle.bottom for k in kids if CT.get(k.CachedControlType) == "Header"), None)
            for e in kids:
                if len(out) >= limit:
                    return
                role, r = CT.get(e.CachedControlType, ""), e.CachedBoundingRectangle
                here = area
                if head and role in ("ListItem", "DataItem"):  # rows disappear under the headings
                    here = (area[0], max(area[1], head), area[2], area[3])
                part = _cut((r.left, r.top, r.right, r.bottom), here)
                if not e.CachedIsOffscreen:
                    out.append((e, part))
                visit(e, bounds if role in OWN_WINDOW else part if _prop(e, P_CAN_SCROLL) is True else here)

        visit(root.BuildUpdatedCache(self.tree), bounds)
        return out

    def in_sight(self, el, rect: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
        """The part of a control's place in a WPF window or in a web page that can be seen now."""
        walker = self.iuia.RawViewWalker if el.CurrentFrameworkId == "Chrome" else self.iuia.ControlViewWalker
        while (el := walker.GetParentElementBuildCache(el, self.tree_up)) and not _prop(el, P_WINDOW) \
                and CT.get(el.CachedControlType) not in OWN_WINDOW:
            if _prop(el, P_CAN_SCROLL) is True:
                r = el.CachedBoundingRectangle
                rect = _cut(rect, (r.left, r.top, r.right, r.bottom))
        return rect

    def _walk(self, root, limit: int) -> list:
        """The same elements as FindAll, one at a time. Slower, but it survives a control whose
        children form an endless loop: Paint's "编辑颜色" (edit colours) dialog has one, and
        FindAll on it never returns and freezes Paint. In WinForms programs an open drop-down
        list contains the whole desktop, so what is inside a ComboBox is left out: the list is
        a window of its own and is read as such."""
        walker = self.iuia.ControlViewWalker
        out, stack = [], [walker.GetFirstChildElementBuildCache(root, self.cache)]
        seen = [set()]  # per level: the children already met under this parent
        while stack and len(out) < limit:
            e = stack[-1]
            if not e:
                stack.pop()
                seen.pop()
                if stack:
                    stack[-1] = walker.GetNextSiblingElementBuildCache(stack[-1], self.cache)
                continue
            r = e.CachedBoundingRectangle
            key = (e.CachedControlType, e.CachedName, r.left, r.top, r.right, r.bottom)
            if (r.right > r.left and key in seen[-1]) or len(seen[-1]) > 1000:
                stack[-1] = None  # going round in circles: done with this parent
                continue
            seen[-1].add(key)
            if not e.CachedIsOffscreen:
                out.append(e)
            stack.append(None if CT.get(e.CachedControlType) == "ComboBox"
                         else walker.GetFirstChildElementBuildCache(e, self.cache))
            seen.append(set())
        return out

    def terminal(self, hwnd: int) -> tuple[tuple[int, int, int, int], list[Item]] | None:
        """The exact lines a terminal shows (OCR takes l for I and 0 for O), and where they are.
        None if this window is not a terminal."""
        if winapi._class(hwnd) not in ("CASCADIA_HOSTING_WINDOW_CLASS", "ConsoleWindowClass"):
            return None
        found = self.iuia.ElementFromHandle(hwnd).FindAll(5, self.iuia.CreatePropertyCondition(P_HAS_TEXT, True))
        for i in range(found.Length):
            e = found.GetElement(i)
            if e.CurrentClassName != "TermControl" and e.CurrentAutomationId != "Text Area" or e.CurrentIsOffscreen:
                continue  # a tab's title
            shown = e.GetCurrentPattern(10014).QueryInterface(self.mod.IUIAutomationTextPattern).GetVisibleRanges()
            if not shown.Length:
                continue
            spots = shown.GetElement(0).GetBoundingRectangles()  # left, top, width, height of each row
            if not spots:
                continue
            r = e.CurrentBoundingRectangle
            lines = [ln.rstrip("\r") for ln in shown.GetElement(0).GetText(-1).split("\n")]
            sizes = [sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in ln) for ln in lines]
            columns = max(set(sizes), key=sizes.count) or 80  # short rows are filled up with blanks
            x, y, w, h = spots[:4]
            out = []
            for line, size in zip(lines, sizes):
                rows = max(1, -(-size // columns))  # a long line goes on in the next row
                if line.strip():
                    used, line = min(columns, size - (len(line) - len(line.rstrip()))), line.rstrip()[:500]
                    spot = (int(x), int(y), int(x + max(1, used) * w / columns), int(y + rows * h))
                    out.append(Item(0, "text", "Text", line, spot, words=reading.by_letter(line, spot) if rows == 1 else []))
                y += rows * h
            return (r.left, r.top, r.right, r.bottom), out
        return None

    def rows(self, ui: list[Item], page: bool) -> list[tuple[Item, list[tuple[str, tuple]]]]:
        """For each text box with several lines the rows it shows, word for word, and the places (left,
        top, width, height) that the program gives for them. page: this is a browser, where the page
        as a whole answers for its text boxes."""
        text = lambda it: it.el.GetCurrentPattern(10014).QueryInterface(self.mod.IUIAutomationTextPattern)
        out = []
        for it in ui:
            l, t, _, b = it.rect
            if it.role not in ("Edit", "Document") or it.el is None or b - t < 45 or "password" in it.flags \
                    or page and it.role == "Document" or any(u.role == "Text" and _in(u.center, it.rect) for u in ui):
                continue  # (what is written in an editor with formatting is often listed piece by piece already)
            found, own = [], _prop(it.el, P_WINDOW)
            with contextlib.suppress(comtypes.COMError, ValueError, StopIteration):
                if page:
                    row = text(next(d for d in reversed(ui) if d.role == "Document" and d.el is not None and _in(it.center, d.rect))) \
                        .RangeFromPoint(ctypes.wintypes.POINT(l + 12, t + 12))
                    row.ExpandToEnclosingUnit(3)  # a line
                    found = self._rows(row, bottom=b)
                elif not (own and (found := background.edit_rows(own & 0xFFFFFFFF, _prop(it.el, P_VALUE) or ""))):
                    shown = text(it).GetVisibleRanges()
                    for i in range(min(shown.Length, MOST_ROWS)):
                        part = shown.GetElement(i)
                        row = part.Clone()
                        row.MoveEndpointByRange(1, part, 0)  # only its beginning
                        row.ExpandToEnclosingUnit(3)
                        found += self._rows(row, part)
            if len(found) > 1:
                out.append((it, found))
        return out

    @staticmethod
    def _rows(row, end=None, bottom: int | None = None) -> list[tuple[str, tuple]]:
        """The text and the place of a row and of those after it, up to the end of a range or down to
        a height on the screen."""
        out, unseen = [], 0
        for _ in range(MOST_ROWS):
            after = row.Clone()
            more = after.Move(3, 1) and after.CompareEndpoints(0, row, 0) > 0
            if more:  # in the text area of a page a row can go on to the end of the text
                row.MoveEndpointByRange(1, after, 0)
            spots = row.GetBoundingRectangles() or ()  # left, top, width, height of each piece
            spots = list(zip(spots[0::4], spots[1::4], spots[2::4], spots[3::4]))
            spots = [s for s in spots if s[2] > 2] or spots[:1]  # without the line break
            unseen = 0 if spots else unseen + 1
            if bottom is not None and (spots and spots[0][1] >= bottom - 4 or unseen > 3):
                break
            if spots:
                x, y = min(s[0] for s in spots), min(s[1] for s in spots)
                out.append((re.sub(r"[\r\n]+$", "", row.GetText(500)).expandtabs(4), (
                    x, y, max(s[0] + s[2] for s in spots) - x, max(s[1] + s[3] for s in spots) - y)))
            if not more or end is not None and after.CompareEndpoints(0, end, 1) >= 0:
                break
            row = after
        return out

    def elements(self, hwnd: int, bounds: tuple[int, int, int, int], limit: int = 2500,
                 careful: bool = False) -> list[Item]:
        root, page, boxes = self.iuia.ElementFromHandle(hwnd), winapi.shows_page(hwnd), []
        if winapi._class(hwnd).startswith(winapi.WPF):
            found = self._in_sight(root, bounds, limit)
        elif careful:
            found = [(e, None) for e in self._walk(root, limit)]
        else:
            arr = root.FindAllBuildCache(4, self.cond, self.cache)  # TreeScope_Descendants
            found = [(arr.GetElement(i), None) for i in range(min(arr.Length, limit))]
        out: list[Item] = []
        seen = set()
        closed = False
        bl, bt, br, bb = bounds
        for e, part in found:
            try:
                role = CT.get(e.CachedControlType, "")
                # The drop-down lists of WPS Office have entries while they are closed, in quite wrong places.
                if role == "List":
                    r = e.CachedBoundingRectangle
                    closed = r.right <= r.left or r.bottom <= r.top
                elif role != "ListItem":
                    closed = False
                elif closed:
                    continue
                if role in ("Window", "TitleBar", "Separator", "Thumb", "ScrollBar", "ToolTip") or not role:
                    continue
                own = _prop(e, P_WINDOW)
                if isinstance(own, int) and own and not winapi.user32.IsWindowVisible(own & 0xFFFFFFFF):
                    continue  # WinForms reports hidden text boxes as visible
                r = e.CachedBoundingRectangle
                rect = part or (r.left, r.top, r.right, r.bottom)
                if rect[2] - rect[0] < 2 or rect[3] - rect[1] < 2:
                    continue
                # keep only the visible part inside the window / screen
                rect = (max(rect[0], bl), max(rect[1], bt), min(rect[2], br), min(rect[3], bb))
                if rect[2] - rect[0] < 2 or rect[3] - rect[1] < 2:
                    continue
                name = _clean(e.CachedName or "")
                focusable = bool(e.CachedIsKeyboardFocusable)
                if role not in INTERACTIVE and role not in LABELS:
                    if not (focusable and name):
                        continue
                number = _number(e) if role in ("Slider", "ProgressBar") else ""
                flags = []
                if not name and role in LABELS and not number:
                    continue
                if not name and not number and role not in NAMELESS_OK:
                    flags.append(UNLABELED)
                    name = _other_name(e)
                if name:
                    if (role, name, rect) in seen:
                        continue
                    seen.add((role, name, rect))
                if not e.CachedIsEnabled:
                    flags.append("disabled")
                if e.CachedHasKeyboardFocus:
                    flags.append("focused")
                if e.CachedIsPassword:
                    flags.append("password")
                if _prop(e, P_HAS_TOGGLE) is True:
                    tog = _prop(e, P_TOGGLE)
                    if isinstance(tog, int):
                        flags.append({0: "off", 1: "on", 2: "mixed"}.get(tog, ""))
                if _prop(e, P_HAS_SELITEM) is True and _prop(e, P_SELECTED) is True:
                    flags.append("selected")
                if _prop(e, P_HAS_EXPAND) is True:
                    exp = _prop(e, P_EXPAND)
                    if isinstance(exp, int) and exp in (0, 1):
                        flags.append("collapsed" if exp == 0 else "expanded")
                val = _prop(e, P_VALUE)
                val = number or (_clean(val) if isinstance(val, str) else "")
                if e.CachedIsPassword:
                    val = "•" * min(len(val), 8) if val else ""
                out.append(Item(0, "ui", role, name, rect, val, [f for f in flags if f], hwnd, el=e))
            except comtypes.COMError:
                continue
        # A browser gives the whole place of what a scrolled part of the page cuts off.
        if page:
            parts = root.FindAllBuildCache(4, self.scrolls, self.raw)
            for r in (parts.GetElement(i).CachedBoundingRectangle for i in range(parts.Length)):
                boxes.append((r.left, r.top, r.right, r.bottom))
        for i in [i for i in out if any(_crosses(i.rect, b) for b in boxes)]:
            try:
                i.rect = self.in_sight(i.el, i.rect)
            except comtypes.COMError:
                continue
            if i.rect[2] - i.rect[0] < 4 or i.rect[3] - i.rect[1] < 4:
                out = [o for o in out if o is not i]
        # The place of an entry of a tree can take in all the entries below it: what one clicks is its text.
        for u in (i for i in out if i.role == "TreeItem" and i.name):
            own = [i for i in out if i.role == "Text" and i.name == u.name and _in(i.center, u.rect)]
            if own:
                first = min(own, key=lambda i: (i.rect[1], i.rect[0]))
                u.rect, u.label = first.rect, first.el
        # The text on a button or a link is often listed once more, as a text.
        same: dict[str, list[Item]] = {}
        for i in out:
            if i.name and i.role in INTERACTIVE and i.role not in ("Document", "Edit"):
                same.setdefault(i.name, []).append(i)
        out = [i for i in out if i.role not in ("Text", "Image") or not any(
            _in(i.center, u.rect) or _in(u.center, i.rect) for u in same.get(i.name, ()))]
        if page:
            # And a link in a list of a web page once more, as the whole entry. The middle of that may be beside the link.
            out = [i for i in out if i.role != "ListItem" or not any(
                u.role in ("Link", "Button", "CheckBox", "RadioButton") and _in(u.center, i.rect) for u in same.get(i.name, ()))]
        # What is written in a control without a name is listed as a text of its own.
        texts = [i.center for i in out if i.name and UNLABELED not in i.flags]
        bare = [i for i in out if UNLABELED in i.flags]
        empty = [i for i in bare if not any(_in(at, i.rect) for at in texts)]
        empty.sort(key=lambda i: not i.name)  # those with a hint first
        left_out = {id(i) for i in bare} - {id(i) for i in empty[:MOST_UNLABELED]}
        return [i for i in out if id(i) not in left_out]

    def focused_field(self, pid: int) -> tuple[int, int, int, int] | None:
        """Where the text field with the keyboard focus is, if it belongs to this program."""
        try:
            e = self.iuia.GetFocusedElement()
            if e.CurrentProcessId != pid or e.CurrentControlType not in (50004, 50030, 50003):
                return None  # Edit, Document, ComboBox
            if e.CurrentControlType == 50030 and e.CurrentFrameworkId == "Chrome":
                return None  # the whole page: nothing in it has the focus
            r = e.CurrentBoundingRectangle
            return r.left, r.top, r.right, r.bottom
        except Exception:
            return None

    def focused_is_password(self) -> bool:
        try:
            return bool(self.iuia.GetFocusedElement().CurrentIsPassword)
        except Exception:
            return False


def _prop(e, pid):
    try:
        v = e.GetCachedPropertyValue(pid)
    except Exception:
        return None
    if isinstance(v, (bool, int, str)):
        return v
    return None


_ws = re.compile(r"\s+")
# The text of many PDF files has the signs for radicals in place of the characters that look the same.
_RADICALS = {c: unicodedata.normalize("NFKC", chr(c)) for c in range(0x2F00, 0x2FD6)}
_RADICALS |= str.maketrans("⺁⺈⺠⻄⻅⻆⻉⻋⻓⻔⻘⻙⻚⻛⻜⻝⻢⻣⻤⻥⻦⻨⻩⻬⻮⻰⻳",
                           "厂刀民西见角贝车长门青韦页风飞食马骨鬼鱼鸟麦黄齐齿龙龟")


def _clean(s: str, n: int = 120) -> str:
    s = _ws.sub(" ", s.translate(_RADICALS)).strip()
    return s if len(s) <= n else s[: n - 1] + "…"


# ---------------------------------------------------------------- OCR

def _is_cjk(ch: str) -> bool:
    if not ch:
        return False
    o = ord(ch)
    return (
        0x2E80 <= o <= 0x9FFF or 0xF900 <= o <= 0xFAFF or 0xFF00 <= o <= 0xFFEF or 0x3000 <= o <= 0x303F
        or unicodedata.category(ch).startswith("P") and o > 0x2000
    )


def _join_words(words: list[tuple[str, tuple[int, int, int, int]]]) -> str:
    out = ""
    prev = None
    for text, rect in words:
        if prev is not None:
            ptext, prect = prev
            gap = rect[0] - prect[2]
            h = max(1, rect[3] - rect[1])
            if not (_is_cjk(ptext[-1]) or _is_cjk(text[0]) or gap < 0.2 * h) or gap > 0.9 * h:
                out += " "
        out += text
        prev = (text, rect)
    return out


class OCR:
    def __init__(self, scale: float = 1.5):
        from winrt.windows.globalization import Language
        from winrt.windows.media.ocr import OcrEngine

        self.scale = scale
        eng = None
        for tag in ("zh-Hans-CN", "zh-Hans", "zh-CN"):
            try:
                eng = OcrEngine.try_create_from_language(Language(tag))
            except Exception:
                eng = None
            if eng:
                break
        self.engine = eng or OcrEngine.try_create_from_user_profile_languages()
        if self.engine is None:
            raise RuntimeError("Windows OCR is not available (no OCR language installed)")

    def read(self, img: Image.Image, offset: tuple[int, int]) -> list[Item]:
        lines = [c for ln in asyncio.run(self._words(img, self.scale)) for c in _split_gaps(ln)]
        places = reading.left_out(img, [box for ln in lines for _, box in ln])
        for by_line in (True, False):
            if places:
                sheet, where = reading.put_together(img, places, by_line)
                words = [w for ln in asyncio.run(self._words(sheet, 1)) for w in ln]
                found = {place: own for place, own in reading.back_in_place(words, where)
                         if not reading.is_sign("".join(text for text, _ in own))}
                lines += found.values()
                places = [p for p in places if p not in found]
        (ox, oy), items = offset, []
        for words in lines:
            words = [(w, (l + ox, t + oy, r + ox, b + oy)) for w, (l, t, r, b) in reading.mend_words(words)]
            text = reading.mend(_clean(_join_words(words), 200))
            if not reading.is_sign(text):
                rect = (min(r[0] for _, r in words), min(r[1] for _, r in words),
                        max(r[2] for _, r in words), max(r[3] for _, r in words))
                items.append(Item(0, "text", "Text", text, rect, words=words))
        return items

    async def _words(self, img: Image.Image, s: float) -> list[list[tuple[str, tuple[int, int, int, int]]]]:
        """The lines of a picture, each as its words with their places."""
        from winrt.windows.graphics.imaging import BitmapAlphaMode, BitmapPixelFormat, SoftwareBitmap
        from winrt.windows.storage.streams import DataWriter

        if s != 1:
            img = img.resize((max(1, int(img.width * s)), max(1, int(img.height * s))), Image.LANCZOS)
        rgba = img.convert("RGBA")
        r, g, b, a = rgba.split()
        data = Image.merge("RGBA", (b, g, r, a)).tobytes()
        w = DataWriter()
        w.write_bytes(data)
        sb = SoftwareBitmap.create_copy_from_buffer(
            w.detach_buffer(), BitmapPixelFormat.BGRA8, img.width, img.height, BitmapAlphaMode.PREMULTIPLIED
        )
        res = await self.engine.recognize_async(sb)
        # It may think that the picture is tilted by a degree or two, and then gives the places in
        # the picture set straight. Far from the middle they are off by a line or more.
        tilt = math.radians(res.text_angle or 0)
        cx, cy, cos, sin = img.width / 2, img.height / 2, math.cos(tilt), math.sin(tilt)
        lines = []
        for ln in res.lines:
            words = []
            for wd in ln.words:
                br = wd.bounding_rect
                dx, dy = br.x + br.width / 2 - cx, br.y + br.height / 2 - cy
                x, y = cx + dx * cos - dy * sin - br.width / 2, cy + dx * sin + dy * cos - br.height / 2
                words.append((wd.text, (int(x / s), int(y / s), int((x + br.width) / s), int((y + br.height) / s))))
            if words:
                lines.append(words)
        return lines


_NUMBER = re.compile(r"[-+¥$€]?\d[\d.,:/%]*")


def _split_gaps(words):
    """Split a line at its wide gaps: columns, or the entries of a menu bar. Numbers side by side
    are columns too, such as the days of a calendar. Chinese has no spaces, so there a gap of most
    of a character already separates two entries, unless single characters are spaced out."""
    heights = sorted(r[3] - r[1] for _, r in words)
    h = max(heights[len(heights) // 2], 1)
    groups, wide = [[words[0]]], []
    for (before, r1), (after, r2) in zip(words, words[1:]):
        gap = r2[0] - r1[2]
        columns = gap > 3.0 * h or gap > h and bool(_NUMBER.fullmatch(before) and _NUMBER.fullmatch(after))
        if columns or gap > 0.6 * h and "\u4e00" <= before[-1] <= "\u9fff" and "\u4e00" <= after[0] <= "\u9fff":
            groups.append([])
            wide.append(columns)
        groups[-1].append((after, r2))
    size = [sum(len(t) for t, _ in g) for g in groups]
    chunk = groups[0]
    for i, columns in enumerate(wide):
        if columns or min(size[i], size[i + 1]) >= 2:
            yield chunk
            chunk = []
        chunk = chunk + groups[i + 1]
    yield chunk


# ---------------------------------------------------------------- snapshot

def grab(region: tuple[int, int, int, int], hwnd: int = 0, own_only: bool = False) -> Image.Image | None:
    """Pixels of a screen region. With hwnd, the region is that window: if another program's
    window covers part of it (an always-on-top window, say), the window is rendered directly
    instead, so the picture shows the window itself. If that fails, the screen is taken as it
    is, or None is returned with own_only: what covers the window is not the model's business."""
    img = None
    if hwnd and _covered(hwnd, region):
        try:
            img = _render_window(hwnd, region)
            if img is not None:
                _add_popups(img, hwnd, region)
        except Exception:  # noqa: BLE001
            img = None
        if img is None and own_only:
            return None
    img = img or ImageGrab.grab(bbox=region, all_screens=True)
    menus.draw(img, hwnd, region)
    return img


def _add_popups(img: Image.Image, hwnd: int, region: tuple[int, int, int, int]) -> None:
    """Draw the window's menus and drop-down lists, which are windows of their own, over its
    picture."""
    for h in reversed(winapi.popups(hwnd)):
        l, t, r, b = winapi.window_rect(h)
        box = (max(l, region[0]), max(t, region[1]), min(r, region[2]), min(b, region[3]))
        if box[2] - box[0] < 8 or box[3] - box[1] < 8:
            continue
        part = _render_window(h, box)
        if part is None:
            continue
        at = (box[0] - region[0], box[1] - region[1])
        if winapi.own_transparency(h) or winapi._class(h).startswith("Microsoft.UI.Content.Popup"):  # black where it is see-through
            filled = part.convert("L").point(lambda v: 255 if v > 8 else 0).getbbox() or (0, 0, 1, 1)
            part, at = part.crop(filled), (at[0] + filled[0], at[1] + filled[1])
        img.paste(part, at)


def see_through(hwnd: int, x: int, y: int) -> bool:
    """Is a menu or a floating bar transparent at this point, so that a click goes through it?"""
    if not winapi.own_transparency(hwnd):
        return False
    l, t, r, b = winapi.window_rect(hwnd)
    img = _render_window(hwnd, (l, t, r, b))
    return img is None or max(img.getpixel((x - l, y - t))) <= 8


@dataclass
class Layer:
    """A menu, a drop-down list or a bubble that lies over a window, and the controls in it."""
    hwnd: int
    box: tuple[int, int, int, int]
    items: list[Item]


def solid_part(hwnd: int) -> tuple[int, int, int, int]:
    """The place of a menu or a bubble without the see-through edge around it."""
    l, t, r, b = winapi.window_rect(hwnd)
    if not winapi.own_transparency(hwnd):
        return l, t, r, b
    img = _render_window(hwnd, (l, t, r, b))
    seen = img and img.convert("L").point(lambda v: 255 if v > 8 else 0).getbbox()
    return (l + seen[0], t + seen[1], l + seen[2], t + seen[3]) if seen else (l, t, l, t)


def beside(rect: tuple[int, int, int, int], over: tuple[int, int, int, int]) -> tuple[int, int, int, int] | None:
    """The largest part of a place that sticks out from under another one."""
    (l, t, r, b), (ol, ot, or_, ob) = rect, over
    parts = [(l, t, min(r, ol), b), (max(l, or_), t, r, b), (l, t, r, min(b, ot)), (l, max(t, ob), r, b)]
    return max((p for p in parts if p[2] - p[0] >= 8 and p[3] - p[1] >= 8),
               key=lambda p: (p[2] - p[0]) * (p[3] - p[1]), default=None)


def clear_part(item: Item, items: list[Item]) -> tuple[int, int, int, int]:
    """The place of a text box without the buttons on it, if one of them lies on its middle. In the address
    bar of File Explorer a click there would open one of the folders of the path."""
    l, t, r, b = item.rect
    on = [o.rect for o in items if o.role in ("Button", "SplitButton") and l <= o.rect[0] and t <= o.rect[1]
          and o.rect[2] <= r and o.rect[3] <= b] if item.role == "Edit" else []
    if not any(_in(item.center, o) for o in on):
        return item.rect
    return beside(item.rect, (min(o[0] for o in on), t, max(o[2] for o in on), b)) or item.rect


def in_layers(ui: list[Item], layers: list[Layer]) -> tuple[list[Item], dict[int, int]]:
    """The controls of a window and of what lies over it (front to back), without those that cannot be
    seen. What sticks out from under a layer is cut down to that part. Also: how many each one hides."""
    out, hidden = [], {}
    same = lambda i, o: i.role == o.role and i.name == o.name and all(abs(p - q) < 4 for p, q in zip(i.center, o.center))
    listing = any(i.role == "ComboBox" and "expanded" in i.flags for i in ui)
    for i in ui:
        n = next((n for n, y in enumerate(layers) if any(same(i, o) for o in y.items)), len(layers))
        if n == len(layers) and listing and i.role == "ListItem":  # the list of a web page: only the page names its entries
            n = next((n for n, y in enumerate(layers) if not y.items and _in(i.center, y.box)), n)
        if n < len(layers):  # many windows list the controls of their menus as well
            i.hwnd = layers[n].hwnd
        rect = i.rect
        for y in layers[:n] if i.role != "Document" else ():
            if y.items and rect and _in(((rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2), y.box):
                rect = beside(rect, y.box)
                if rect is None:
                    hidden[y.hwnd] = hidden.get(y.hwnd, 0) + 1
        if rect is not None:
            i.rect = rect
            out.append(i)
    return out, hidden


def with_popups(hwnd: int, region: tuple[int, int, int, int], screen: tuple[int, int, int, int]):
    """The region, made larger where a menu or list of the window sticks out of it."""
    l, t, r, b = region
    for pl, pt, pr, pb in [winapi.window_rect(h) for h in winapi.popups(hwnd)] + menus.boxes(hwnd):
        l, t, r, b = min(l, pl), min(t, pt), max(r, pr), max(b, pb)
    return (max(l, screen[0]), max(t, screen[1]), min(r, screen[2]), min(b, screen[3]))


def _covered(hwnd: int, region: tuple[int, int, int, int]) -> bool:
    """Does another program's window cover a part of this one, be it only a notification that lies
    over its edge?"""
    pid, theirs = winapi.window_pid(hwnd), {hwnd, 0}
    l, t, r, b = region
    across, down = max(1, (r - l - 20) // 40), max(1, (b - t - 20) // 40)  # a point every 40 pixels
    for i in range(across + 1):
        for j in range(down + 1):
            h = winapi.window_at(l + 10 + (r - l - 20) * i // across, t + 10 + (b - t - 20) * j // down)
            if h not in theirs:
                if winapi.window_pid(h) != pid:
                    return True
                theirs.add(h)
    return False


def _render_window(hwnd: int, region: tuple[int, int, int, int]) -> Image.Image | None:
    """Render a window with PrintWindow(PW_RENDERFULLCONTENT) and cut out the region.
    Returns None when the window cannot be rendered this way (the result is blank)."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    # Every handle passes through declared types: device-context handles are often
    # above 2**31 (e.g. 0xffffffffc301087d), which an undeclared int argument cannot hold.
    user32.GetDC.argtypes = (wintypes.HWND,)
    user32.GetDC.restype = wintypes.HDC
    gdi32.CreateCompatibleDC.argtypes = (wintypes.HDC,)
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.CreateCompatibleBitmap.argtypes = (wintypes.HDC, ctypes.c_int, ctypes.c_int)
    gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    user32.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.SelectObject.argtypes = (wintypes.HDC, wintypes.HGDIOBJ)
    gdi32.GetDIBits.argtypes = (wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
                                ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT)
    user32.PrintWindow.argtypes = (wintypes.HWND, wintypes.HDC, wintypes.UINT)
    user32.ReleaseDC.argtypes = (wintypes.HWND, wintypes.HDC)
    gdi32.DeleteObject.argtypes = (wintypes.HGDIOBJ,)
    gdi32.DeleteDC.argtypes = (wintypes.HDC,)

    wr = wintypes.RECT()
    if not user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(wr)):
        return None
    w, h = wr.right - wr.left, wr.bottom - wr.top
    if w <= 0 or h <= 0:
        return None
    screen_dc = user32.GetDC(None)
    mem_dc = gdi32.CreateCompatibleDC(screen_dc)
    bmp = gdi32.CreateCompatibleBitmap(screen_dc, w, h)
    old = gdi32.SelectObject(mem_dc, bmp)
    try:
        if not user32.PrintWindow(wintypes.HWND(hwnd), mem_dc, 2):  # PW_RENDERFULLCONTENT
            return None

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                        ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD),
                        ("biCompression", wintypes.DWORD), ("biSizeImage", wintypes.DWORD),
                        ("biXPelsPerMeter", wintypes.LONG), ("biYPelsPerMeter", wintypes.LONG),
                        ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]

        bi = BITMAPINFOHEADER()
        bi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bi.biWidth, bi.biHeight = w, -h  # top-down rows
        bi.biPlanes, bi.biBitCount = 1, 32
        buf = ctypes.create_string_buffer(w * h * 4)
        gdi32.SelectObject(mem_dc, old)
        old = None
        if gdi32.GetDIBits(mem_dc, bmp, 0, h, buf, ctypes.byref(bi), 0) != h:
            return None
        img = Image.frombuffer("RGB", (w, h), buf.raw, "raw", "BGRX", 0, 1)
    finally:
        if old is not None:
            gdi32.SelectObject(mem_dc, old)
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(None, screen_dc)
    scale = winapi.magnified(hwnd)
    if scale > 1.01:  # such a window gives its picture in its own, smaller size
        small = (min(w, round(w / scale)), min(h, round(h / scale)))
        if not any(img.crop(rest).getbbox() for rest in ((small[0] + 2, 0, w, h), (0, small[1] + 2, w, h))):
            img = img.crop((0, 0) + small).resize((w, h), Image.LANCZOS)
    box = (max(region[0], wr.left), max(region[1], wr.top), min(region[2], wr.right), min(region[3], wr.bottom))
    if box[2] <= box[0] or box[3] <= box[1]:
        return None
    img = img.crop((box[0] - wr.left, box[1] - wr.top, box[2] - wr.left, box[3] - wr.top))
    lo, hi = img.convert("L").getextrema()
    if hi - lo < 8:  # blank: this window does not render off-screen
        return None
    if box != tuple(region):  # a menu sticks out of the window
        whole = Image.new("RGB", (region[2] - region[0], region[3] - region[1]), (128, 128, 128))
        whole.paste(img, (box[0] - region[0], box[1] - region[1]))
        return whole
    return img


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s)).lower()


def _cut(rect: tuple[int, int, int, int], area: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    """The part of a rectangle that lies within an area; it may be empty."""
    return max(rect[0], area[0]), max(rect[1], area[1]), min(rect[2], area[2]), min(rect[3], area[3])


def _crosses(rect: tuple[int, int, int, int], area: tuple[int, int, int, int]) -> bool:
    """Does only a part of a place lie within an area?"""
    l, t, r, b = _cut(rect, area)
    return l < r and t < b and (l, t, r, b) != tuple(rect)


def _in(at: tuple[int, int], rect: tuple[int, int, int, int]) -> bool:
    return rect[0] <= at[0] < rect[2] and rect[1] <= at[1] < rect[3]


def _number(e) -> str:
    """Where a slider or a progress bar stands."""
    try:
        if _prop(e, P_HAS_RANGE) is not True:
            return ""
        now, least, most = (float(_prop(e, p)) for p in (P_RANGE, P_LEAST, P_MOST))
        return "%g (from %g to %g)" % (now, least, most)
    except (TypeError, ValueError):
        return ""


def _other_name(e) -> str:
    """Something that tells what a control without a name is for: its hint, or what its programmer
    called it (btnRefresh)."""
    hint, own = _prop(e, P_HELP), _prop(e, P_ID)
    if isinstance(hint, str) and hint.strip():
        return _clean(hint)
    own = own.strip() if isinstance(own, str) else ""
    word = re.fullmatch(r"[A-Za-z][\w.:-]{2,39}", own) and re.search("[A-Za-z]{3}", own) and not re.search(r"\d{4}", own)
    return own if word else ""


def _likeness(piece: str, line: str) -> float:
    """How much of a recognized piece is found in a line, in the same order (1 = all of it)."""
    blocks = difflib.SequenceMatcher(None, piece, line, autojunk=False).get_matching_blocks()
    return sum(b.size for b in blocks if b.size > 1) / len(piece)


def put_rows(rows: list, text: list[Item], hwnd: int, above: list) -> tuple[list[Item], list[Item]]:
    """Put the rows that text boxes say they show where they really are, and leave out what was
    recognized there. Programs give the places in different ways: on the screen, from the corner of
    the box, and either of them without the enlargement of the screen. The right way is the one that agrees
    best with what was recognized; if none does, the text stays as it was recognized."""
    corner, out = ctypes.wintypes.POINT(), []
    winapi.user32.ClientToScreen(ctypes.wintypes.HWND(hwnd), ctypes.byref(corner))
    scales = (1, winapi.magnified(hwnd), winapi.user32.GetDpiForWindow(ctypes.wintypes.HWND(hwnd)) / 96)  # WPF: the last
    free = lambda i: not any(_in(i.center, a) for a in above)  # menus and lists that lie above
    for box, said in rows:
        l, t, *_ = box.rect
        inside = [i for i in text if _in(i.center, box.rect) and free(i)]
        sure = [(i, a) for i in inside if len(a := reading.alike(i.name)) > 3]
        best, most = [], 0
        for x0, y0, k in dict.fromkeys(w for k in scales for w in ((corner.x * (1 - k), corner.y * (1 - k), k), (l, t, k))):
            put = []
            for line, (x, y, w, h) in said:
                whole = tuple(round(v) for v in (x0 + x * k, y0 + y * k, x0 + (x + w) * k, y0 + (y + h) * k))
                seen = _cut(whole, box.rect)
                if line.strip() and seen[2] - seen[0] > 1 and seen[3] - seen[1] > max(5, 0.4 * h * k):
                    put.append((line, whole, seen, reading.alike(line)))
            agree = sum(max((_likeness(a, own) for _, _, seen, own in put if _in(i.center, seen)), default=0) for i, a in sure)
            if agree > most:
                best, most = put, agree
        if most < 0.5 * len(sure) or not best:
            continue
        for line, whole, seen, _ in best:
            here = sorted((i for i in inside if _in(i.center, seen)), key=lambda i: i.rect[0])
            letters = reading.by_letter(line, whole, [w for i in here for w in i.words])
            row = Item(0, "text", "Text", line.rstrip()[:500], seen, words=[w for w in letters if _in(((w[1][0] + w[1][2]) // 2, seen[1]), seen)])
            if free(row):
                out.append(row)
            inside = [i for i in inside if i not in here]
            text = [i for i in text if not any(i is h for h in here)]
        box.value = ""
        box.flags.append(LISTED)
    return out, text


def merge(ui: list[Item], text: list[Item]) -> list[Item]:
    """Drop OCR lines that only repeat what UI Automation already reports at that spot, and use
    them to name controls that have no name."""
    kept_text = []
    named = [(u, reading.alike(u.name + " " + u.value)) for u in ui if u.name and UNLABELED not in u.flags]
    bare = [u for u in ui if UNLABELED in u.flags]
    for t in text:
        if _is_listed(t.name, t.center, named) or t.words and len(t.words) > 1 \
                and all(reading.is_sign(w) or _is_listed(w, ((r[0] + r[2]) // 2, (r[1] + r[3]) // 2), named) for w, r in t.words):
            continue
        last = next((u for u, own in named if _is_end(u, own, t)), None)
        if last is not None:
            last.rect = (min(last.rect[0], t.rect[0]), min(last.rect[1], t.rect[1]),
                         max(last.rect[2], t.rect[2]), max(last.rect[3], t.rect[3]))
            continue
        button = next((u for u in bare if _in(t.center, u.rect)), None)
        if button is None:
            kept_text.append(t)
        elif len(reading.alike(t.name)) > 1 or any(_is_cjk(c) for c in t.name):
            button.name = t.name if UNLABELED in button.flags else button.name + " " + t.name
            button.flags = [f for f in button.flags if f != UNLABELED]
        # else a picture that was taken for a letter
    return ui + kept_text


def _is_end(u: Item, own: str, text: Item) -> bool:
    """Does a control say the same as this piece of recognized text, but claims only a part of its
    place? The PDF viewer of Chromium gives the place of the last letter."""
    if u.role in HOLDERS or u.role == "Document" or not _in(u.center, text.rect) \
            or 2 * (u.rect[2] - u.rect[0]) > text.rect[2] - text.rect[0]:
        return False
    said = reading.alike(text.name)
    return len(said) > 1 and len(own) >= 0.9 * len(said) and difflib.SequenceMatcher(None, said, own).ratio() >= 0.6


def _is_listed(text: str, center: tuple[int, int], named: list[tuple[Item, str]]) -> bool:
    """Does a control at this point say the same as this piece of recognized text?"""
    said = reading.alike(reading.without_signs(text))
    for u, own in named:
        if not _in(center, u.rect):
            continue
        if u.role in HOLDERS:  # what is in it is something else, only its own title is not
            title = reading.alike(u.name)
            if said == title or len(said) > 3 and difflib.SequenceMatcher(None, said, title).ratio() >= 0.8:
                return True
            continue
        if len(said) <= 2 and u.role != "Document":
            return True  # a picture on the control, taken for a letter
        if said in own or len(own) >= 2 and own in said and len(said) - len(own) <= 2:
            return True
        if u.role != "Document" and difflib.SequenceMatcher(None, said, own).ratio() >= 0.6:
            return True
    return False


def reading_order(items: list[Item]) -> list[Item]:
    return sorted(items, key=lambda it: (round(it.center[1] / 12), it.rect[0]))


def describe(snap: Snapshot, max_items: int, blocked: set[str]) -> str:
    vx, vy, vw, vh = winapi.virtual_screen()
    lines = []
    cx, cy = winapi.cursor_pos()
    lines.append("Screen %dx%d (physical pixels, origin %d,%d). Mouse at (%d,%d)." % (vw, vh, vx, vy, cx, cy))
    fg = winapi.foreground()
    lines.append("Open windows (front to back; * = active):")
    for i, w in enumerate(snap.windows[:20], 1):
        l, t, r, b = w.rect
        state = " minimized" if w.minimized else " at (%d,%d)-(%d,%d)" % (l, t, r, b)
        mark = "*" if w.hwnd == fg else " "
        note = "  [this is the chat app: do not click or type here]" if w.exe.lower() in blocked else ""
        lines.append(" %s W%d \"%s\" [%s]%s%s" % (mark, i, _clean(w.title, 70), w.exe, state, note))
    if len(snap.windows) > 20:
        lines.append("   ... %d more windows" % (len(snap.windows) - 20))
    lines.append("")
    if snap.window is not None:
        w = snap.window
        lines.append("Contents of \"%s\" [%s], region (%d,%d)-(%d,%d):" % ((_clean(w.title, 70), w.exe) + snap.region))
    else:
        lines.append("Contents of the whole screen (%d,%d)-(%d,%d):" % snap.region)
    shown = snap.items[:max_items]
    for it in shown:
        x, y = it.center
        if it.kind == "ui":
            s = "[%d] %s \"%s\"" % (it.id, it.role, it.name)
            if it.value and it.value != it.name:
                s += " value=\"%s\"" % _clean(it.value)  # all that merge() takes for listed
        else:
            s = "[%d] text \"%s\"" % (it.id, it.name)
        s += " @(%d,%d)" % (x, y)
        if it.flags:
            s += " " + ",".join(it.flags)
        lines.append("  " + s)
    if not shown:
        lines.append("  (nothing readable found)")
    if len(snap.items) > max_items:
        lines.append("  ... %d more items not shown (call observe with a larger max_items)" % (len(snap.items) - max_items))
    for n in snap.notes:
        lines.append("Note: " + n)
    if any(it.role == "Slider" for it in shown):
        lines.append("Note: To set a slider, type_text the number with the slider as the target.")
    if any(LISTED in it.flags for it in shown):
        lines.append("Note: Click a line or a word in a text box to put the text cursor there. type_text with the box "
                     "itself as the target adds to the end of its text.")
    return "\n".join(lines)
