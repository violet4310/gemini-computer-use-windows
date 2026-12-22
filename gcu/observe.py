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
import re
import time
import unicodedata
from dataclasses import dataclass, field

from . import winapi  # noqa: F401  (sets DPI awareness first)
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
NAMELESS_OK = {"Edit", "Document", "ComboBox"}

P_NAME, P_TYPE, P_RECT, P_OFFSCREEN, P_ENABLED = 30005, 30003, 30001, 30022, 30010
P_FOCUS, P_FOCUSABLE, P_PASSWORD, P_CONTROL = 30008, 30009, 30019, 30017
P_VALUE, P_TOGGLE, P_SELECTED, P_EXPAND = 30045, 30086, 30079, 30070
P_HAS_TOGGLE, P_HAS_EXPAND, P_HAS_SELITEM = 30041, 30028, 30036
PROPS = (P_NAME, P_TYPE, P_RECT, P_OFFSCREEN, P_ENABLED, P_FOCUS, P_FOCUSABLE, P_PASSWORD, P_VALUE, P_TOGGLE,
         P_SELECTED, P_EXPAND, P_HAS_TOGGLE, P_HAS_EXPAND, P_HAS_SELITEM)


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
        self.iuia = comtypes.client.CreateObject(
            "{ff48dba4-60ef-4201-aa87-54103eef594e}", interface=self.mod.IUIAutomation
        )
        try:
            iu2 = self.iuia.QueryInterface(self.mod.IUIAutomation2)
            iu2.ConnectionTimeout = 2000
            iu2.TransactionTimeout = 4000
        except Exception:
            pass
        cr = self.iuia.CreateCacheRequest()
        for p in PROPS:
            cr.AddProperty(p)
        self.cache = cr
        self.cond = self.iuia.CreateAndCondition(
            self.iuia.CreatePropertyCondition(P_OFFSCREEN, False),
            self.iuia.CreatePropertyCondition(P_CONTROL, True),
        )

    def _walk(self, root, limit: int) -> list:
        """The same elements as FindAll, one at a time. Slower, but it survives a control whose
        children form an endless loop: Paint's "编辑颜色" (edit colours) dialog has one, and
        FindAll on it never returns and freezes Paint."""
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
            stack.append(walker.GetFirstChildElementBuildCache(e, self.cache))
            seen.append(set())
        return out

    def elements(self, hwnd: int, bounds: tuple[int, int, int, int], limit: int = 2500,
                 careful: bool = False) -> list[Item]:
        root = self.iuia.ElementFromHandle(hwnd)
        if careful:
            found = self._walk(root, limit)
        else:
            arr = root.FindAllBuildCache(4, self.cond, self.cache)  # TreeScope_Descendants
            found = [arr.GetElement(i) for i in range(min(arr.Length, limit))]
        out: list[Item] = []
        bl, bt, br, bb = bounds
        for e in found:
            try:
                role = CT.get(e.CachedControlType, "")
                if not role or role in ("Window", "TitleBar", "Separator", "Thumb", "ScrollBar", "ToolTip"):
                    continue
                r = e.CachedBoundingRectangle
                rect = (r.left, r.top, r.right, r.bottom)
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
                if not name and role not in NAMELESS_OK:
                    continue
                if role in LABELS and not name:
                    continue
                flags = []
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
                val = _clean(val) if isinstance(val, str) else ""
                if e.CachedIsPassword:
                    val = "•" * min(len(val), 8) if val else ""
                out.append(Item(0, "ui", role, name, rect, val, [f for f in flags if f], hwnd))
            except comtypes.COMError:
                continue
        return out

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


def _clean(s: str, n: int = 120) -> str:
    s = _ws.sub(" ", s).strip()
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
            if not (_is_cjk(ptext[-1]) or _is_cjk(text[0])) or gap > 0.9 * h:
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
        return asyncio.run(self._read(img, offset))

    async def _read(self, img: Image.Image, offset: tuple[int, int]) -> list[Item]:
        from winrt.windows.graphics.imaging import BitmapAlphaMode, BitmapPixelFormat, SoftwareBitmap
        from winrt.windows.storage.streams import DataWriter

        s = self.scale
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
        ox, oy = offset
        items: list[Item] = []
        for ln in res.lines:
            words = []
            for wd in ln.words:
                br = wd.bounding_rect
                rect = (
                    int(ox + br.x / s), int(oy + br.y / s),
                    int(ox + (br.x + br.width) / s), int(oy + (br.y + br.height) / s),
                )
                words.append((wd.text, rect))
            if not words:
                continue
            # Windows OCR may merge far-apart text into one line; split on wide gaps.
            for chunk in _split_gaps(words):
                text = _clean(_join_words(chunk), 200)
                if not text or not any(ch.isalnum() for ch in text):
                    continue
                rect = (
                    min(r[0] for _, r in chunk), min(r[1] for _, r in chunk),
                    max(r[2] for _, r in chunk), max(r[3] for _, r in chunk),
                )
                items.append(Item(0, "text", "Text", text, rect, words=chunk))
        return items


def _split_gaps(words):
    chunk = [words[0]]
    for wd in words[1:]:
        prev = chunk[-1][1]
        h = max(prev[3] - prev[1], wd[1][3] - wd[1][1], 1)
        if wd[1][0] - prev[2] > 3.0 * h:
            yield chunk
            chunk = [wd]
        else:
            chunk.append(wd)
    yield chunk


# ---------------------------------------------------------------- snapshot

def grab(region: tuple[int, int, int, int], hwnd: int = 0) -> Image.Image:
    """Pixels of a screen region. With hwnd, the region is that window: if another program's
    window covers part of it (an always-on-top window, say), the window is rendered directly
    instead, so the picture shows the window itself. When nothing covers it, the plain screen
    grab is kept, because it also shows the window's own menus and popups."""
    if hwnd and _covered(hwnd, region):
        try:
            img = _render_window(hwnd, region)
        except Exception:  # noqa: BLE001  (fall back to the plain grab below)
            img = None
        if img is not None:
            return img
    return ImageGrab.grab(bbox=region, all_screens=True)


def _covered(hwnd: int, region: tuple[int, int, int, int]) -> bool:
    pid = winapi.window_pid(hwnd)
    l, t, r, b = region
    for i in range(1, 8):
        for j in range(1, 8):
            x = l + (r - l) * i // 8
            y = t + (b - t) * j // 8
            h = winapi.window_at(x, y)
            if h and h != hwnd and winapi.window_pid(h) != pid:
                return True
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
    box = (region[0] - wr.left, region[1] - wr.top, region[2] - wr.left, region[3] - wr.top)
    img = img.crop(box)
    lo, hi = img.convert("L").getextrema()
    if hi - lo < 8:  # blank: this window does not render off-screen
        return None
    return img


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", s).lower()


def merge(ui: list[Item], text: list[Item]) -> list[Item]:
    """Drop OCR lines that only repeat what UI Automation already reports at that spot."""
    import difflib

    kept_text = []
    for t in text:
        cx, cy = t.center
        nt = _norm(t.name)
        dup = False
        for u in ui:
            l, tp, r, b = u.rect
            if not (l <= cx <= r and tp <= cy <= b) or not u.name:
                continue
            nu = _norm(u.name + u.value)
            if len(nt) <= 2 and u.role != "Document":
                dup = True  # icon glyphs misread as letters on a named control
            elif nt in nu or (len(nu) >= 2 and nu in nt and len(nt) - len(nu) <= 2):
                dup = True
            elif u.role not in ("Document", "Pane", "Group") and difflib.SequenceMatcher(None, nt, nu).ratio() >= 0.6:
                dup = True
            if dup:
                break
        if not dup:
            kept_text.append(t)
    return ui + kept_text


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
                s += " value=\"%s\"" % _clean(it.value, 80)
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
    return "\n".join(lines)
