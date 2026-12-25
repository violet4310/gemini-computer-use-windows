"""Menu bars of classic programs, worked without being opened.

Windows opens a menu bar only in the window that has the focus. In the background the entries of
a menu are read instead and listed as if it were open, and the command of the chosen one is sent
to the program. That is all that Windows itself does when an entry is chosen."""

from __future__ import annotations

import contextlib
import ctypes
import functools
import re
import time
from ctypes import wintypes
from dataclasses import dataclass, field

from PIL import Image, ImageDraw, ImageFont

from . import winapi

_u = winapi.user32
_send = _u.SendMessageTimeoutW


class MENUITEMINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("fMask", wintypes.UINT), ("fType", wintypes.UINT), ("fState", wintypes.UINT),
                ("wID", wintypes.UINT), ("hSubMenu", wintypes.HMENU), ("hbmpChecked", wintypes.HBITMAP),
                ("hbmpUnchecked", wintypes.HBITMAP), ("dwItemData", ctypes.c_size_t), ("dwTypeData", ctypes.c_void_p),
                ("cch", wintypes.UINT), ("hbmpItem", wintypes.HBITMAP)]


class MENUINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("fMask", wintypes.DWORD), ("dwStyle", wintypes.DWORD), ("cyMax", wintypes.UINT),
                ("hbrBack", wintypes.HBRUSH), ("dwContextHelpID", wintypes.DWORD), ("dwMenuData", ctypes.c_size_t)]


def _count(menu: int) -> int:
    return max(0, _u.GetMenuItemCount(wintypes.HMENU(menu)))


_get_menu = ctypes.WINFUNCTYPE(ctypes.c_void_p, wintypes.HWND)(("GetMenu", _u))
_get_sub_menu = ctypes.WINFUNCTYPE(ctypes.c_void_p, wintypes.HMENU, ctypes.c_int)(("GetSubMenu", _u))


@dataclass
class Entry:
    place: int  # its number in the menu, counting lines as well
    name: str
    letter: str  # the underlined one
    id: int
    sub: int  # the menu it opens, 0 if it is a command
    flags: list[str]
    rect: tuple[int, int, int, int] = (0, 0, 0, 0)


@dataclass
class _State:
    hwnd: int = 0
    path: list[int] = field(default_factory=list)  # places of the entries whose menus are open
    levels: list[list[Entry]] = field(default_factory=list)  # what these menus hold
    boxes: list[tuple[int, int, int, int]] = field(default_factory=list)
    origin: tuple[int, int] = (0, 0)  # where the window was
    bar: bool = False  # Alt was pressed: the next letter is for the bar
    mark: int = -1  # the entry that the arrow keys have reached


_open = _State()


class Unreadable(Exception):
    """This menu cannot be worked without opening it."""


def _read(menu: int) -> list[Entry]:
    """The entries of a menu. Some programs draw them themselves, which hides their names."""
    entries = []
    for i in range(_count(menu)):
        text = ctypes.create_unicode_buffer(400)
        info = MENUITEMINFO(cbSize=ctypes.sizeof(MENUITEMINFO), fMask=0x1 | 0x2 | 0x4 | 0x40 | 0x100,
                            dwTypeData=ctypes.addressof(text), cch=400)
        if not _u.GetMenuItemInfoW(wintypes.HMENU(menu), i, True, ctypes.byref(info)) or info.fType & 0x800:
            continue  # gone, or a line
        if not text.value.strip():
            if info.fType & 0x100:  # MFT_OWNERDRAW
                raise Unreadable
            continue
        label, _, keys = text.value.partition("\t")
        letter = re.search(r"&([^&\s])", label.replace("&&", ""))
        name = re.sub(r"&(.)", r"\1", label).strip()
        flags = [keys.strip()] * bool(keys.strip()) + ["collapsed"] * bool(info.hSubMenu)
        flags += ["disabled"] * bool(info.fState & 3) + ["on"] * bool(info.fState & 8)
        entries.append(Entry(i, name, (letter.group(1) if letter else name[:1]).upper(), info.wID, info.hSubMenu or 0, flags))
    return entries


def _bar(hwnd: int) -> list[Entry]:
    """The entries of a window's menu bar, with the places where they show."""
    menu = _get_menu(hwnd) or 0
    if not menu or not _u.IsMenu(wintypes.HMENU(menu)):
        return []
    entries = []
    with contextlib.suppress(Unreadable):
        for e in _read(menu):
            r = wintypes.RECT()
            if _u.GetMenuItemRect(wintypes.HWND(hwnd), wintypes.HMENU(menu), e.place, ctypes.byref(r)) and r.right > r.left:
                e.rect = (r.left, r.top, r.right, r.bottom)
                entries.append(e)
    return entries


def _tell(hwnd: int, msg: int, wparam: int = 0, lparam: int = 0) -> None:
    done = ctypes.c_size_t()
    _send(hwnd, msg, wparam, lparam, 2, 3000, ctypes.byref(done))


def _menu_at(hwnd: int, path: list[int]) -> int:
    menu = _get_menu(hwnd) or 0
    for place in path:
        menu = _get_sub_menu(menu, place) or 0 if menu else 0
    return menu


def _walk(hwnd: int, path: list[int]) -> list[list[Entry]]:
    """What the menus along this path hold. The program is told that they open, because many
    fill them or switch entries on and off only then, and then that they are closed."""
    _read(_menu_at(hwnd, path[:1]))  # before the program is told anything: can it be read at all?
    levels, opened = [], []
    _tell(hwnd, 0x0211)  # WM_ENTERMENULOOP
    _tell(hwnd, 0x0116, _menu_at(hwnd, []))  # WM_INITMENU
    try:
        for n in range(1, len(path) + 1):
            menu = _menu_at(hwnd, path[:n])
            if not menu:
                break
            _tell(hwnd, 0x0117, menu, path[n - 1])  # WM_INITMENUPOPUP
            opened.append(menu)
            levels.append(_read(_menu_at(hwnd, path[:n])))
    finally:
        for menu in reversed(opened):
            _tell(hwnd, 0x0125, menu)  # WM_UNINITMENUPOPUP
        _tell(hwnd, 0x0212)  # WM_EXITMENULOOP
    return levels


# ------------------------------------------------------------ what is open

def close() -> None:
    global _open
    _open = _State()


def is_open(hwnd: int) -> bool:
    return bool(hwnd) and _open.hwnd == hwnd and bool(_open.levels or _open.bar)


def _shift(hwnd: int) -> tuple[int, int]:
    """How far the window has been moved since the menu was opened."""
    x, y = winapi.window_rect(hwnd)[:2]
    return x - _open.origin[0], y - _open.origin[1]


def _moved(rect, by) -> tuple[int, int, int, int]:
    return rect[0] + by[0], rect[1] + by[1], rect[2] + by[0], rect[3] + by[1]


def boxes(hwnd: int) -> list[tuple[int, int, int, int]]:
    """The places on the screen that the open menus of a window would take."""
    return [_moved(b, _shift(hwnd)) for b in _open.boxes] if is_open(hwnd) else []


def entries(hwnd: int) -> list[Entry]:
    """The entries of the open menus of a window. Only the innermost ones that show at their place."""
    found = []
    if is_open(hwnd):
        by, over = _shift(hwnd), boxes(hwnd)
        for n, level in enumerate(_open.levels):
            for e in level:
                rect, flags = _moved(e.rect, by), list(e.flags)
                x, y = (rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2
                if any(l <= x < r and t <= y < b for l, t, r, b in over[n + 1:]):
                    continue
                if n + 1 < len(_open.path) and _open.path[n + 1] == e.place:
                    flags = ["expanded" if f == "collapsed" else f for f in flags]
                if n + 1 == len(_open.levels) and e.place == _open.mark:
                    flags.append("focused")
                found.append(Entry(e.place, e.name, e.letter, e.id, e.sub, flags, rect))
    return found


def opened_from(hwnd: int) -> tuple[int, int, int, int] | None:
    """The entry of the menu bar whose menu is open."""
    if not is_open(hwnd) or not _open.path:
        return None
    return next((e.rect for e in _bar(hwnd) if e.place == _open.path[0]), None)


def holds(hwnd: int, x: int, y: int) -> bool:
    return any(l <= x < r and t <= y < b for l, t, r, b in boxes(hwnd))


def on_bar(hwnd: int, x: int, y: int) -> bool:
    """Is this point on an entry of a classic menu bar?"""
    return any(l <= x < r and t <= y < b for l, t, r, b in (e.rect for e in _bar(hwnd)))


# ------------------------------------------------------------ choosing

def click(hwnd: int, x: int, y: int) -> str:
    """A click on an entry of the menu bar or of an open menu. Returns what it did."""
    if holds(hwnd, x, y):
        by = _shift(hwnd)
        for n in reversed(range(len(_open.levels))):
            l, t, r, b = _moved(_open.boxes[n], by)
            if l <= x < r and t <= y < b:
                for e in _open.levels[n]:
                    l, t, r, b = _moved(e.rect, by)
                    if t <= y < b:
                        return _choose(hwnd, _open.path[:n + 1], e)
                return "nothing is there"
    for e in _bar(hwnd):
        l, t, r, b = e.rect
        if l <= x < r and t <= y < b:
            if is_open(hwnd) and _open.path[:1] == [e.place]:
                close()
                return "closed the menu"
            return _choose(hwnd, [], e)
    return ""


def _choose(hwnd: int, path: list[int], e: Entry) -> str:
    """Open the menu of an entry, or send its command to the program."""
    global _open
    if "disabled" in e.flags:
        return "that entry is disabled"
    if e.sub:
        levels = _walk(hwnd, path + [e.place])
        if len(levels) <= len(path):
            raise Unreadable
        _open = _State(hwnd, path + [e.place], levels, origin=tuple(winapi.window_rect(hwnd)[:2]))
        _lay_out(hwnd)
        return "opened its menu"
    if path:  # as it is now: the program may have changed the menu since it was read
        levels = _walk(hwnd, path)
        now = [n for n in levels[-1] if n.name == e.name] if len(levels) == len(path) else []
        e = next((n for n in now if n.place == e.place), now[0] if now else None)
        if e is None or "disabled" in e.flags:
            close()
            return "that entry is gone" if e is None else "that entry is disabled"
    close()
    menu, info = _menu_at(hwnd, path), MENUINFO(cbSize=ctypes.sizeof(MENUINFO), fMask=0x10)
    by_place = any(_u.GetMenuInfo(wintypes.HMENU(m), ctypes.byref(info)) and info.dwStyle & 0x08000000  # MNS_NOTIFYBYPOS
                   for m in (_menu_at(hwnd, []), menu))
    msg = (0x0126, e.place, menu) if by_place else (0x0111, e.id & 0xFFFF, 0)  # WM_MENUCOMMAND, WM_COMMAND
    if not _u.PostMessageW(wintypes.HWND(hwnd), msg[0], ctypes.c_size_t(msg[1]), ctypes.c_ssize_t(msg[2])):
        raise Unreadable  # a program with more rights than this one
    return "chosen"


def _choose_by_key(hwnd: int, path: list[int], e: Entry) -> str:
    did = _choose(hwnd, path, e)
    if is_open(hwnd):  # a menu opened with the keyboard has its first entry marked
        _open.mark = next((n.place for n in _open.levels[-1] if "disabled" not in n.flags), -1)
    return did


def _key(hwnd: int, vks: list[int]) -> str:
    """One key for a menu. Returns what it did, "" if it is not for a menu."""
    global _open
    alone, vk = len(vks) == 1, vks[-1]
    letter = chr(vk) if 0x30 <= vk <= 0x5A else ""
    if vks in ([0x12], [0x79]) or len(vks) == 2 and vks[0] == 0x12 and letter:  # Alt, F10, Alt and a letter
        bar = _bar(hwnd)
        if not bar:
            return ""
        if not letter:
            was = is_open(hwnd)
            _open = _State() if was else _State(hwnd, bar=True, origin=tuple(winapi.window_rect(hwnd)[:2]))
            return "closed the menu" if was else "the menu bar has the keyboard"
        e = next((e for e in bar if e.letter == letter), None)
        return _choose_by_key(hwnd, [], e) if e is not None else ""
    if not is_open(hwnd) or not alone:
        return ""
    level = _open.levels[-1] if _open.levels else _bar(hwnd)
    usable = [e for e in level if "disabled" not in e.flags]
    at = next((i for i, e in enumerate(usable) if e.place == _open.mark), -1)
    if letter:
        e = next((e for e in level if e.letter == letter), None)
        return _choose_by_key(hwnd, list(_open.path), e) if e is not None else "no entry has this letter"
    if vk == 0x1B or vk == 0x25 and len(_open.path) > 1:  # Escape; Left in a submenu
        if len(_open.path) > 1:
            _open.mark = _open.path[-1]
            for part in (_open.path, _open.levels, _open.boxes):
                part.pop()
            return "closed the submenu"
        close()
        return "closed the menu"
    if vk in (0x26, 0x28, 0x24, 0x23) and _open.levels and usable:  # Up, Down, Home, End
        _open.mark = usable[{0x26: at - 1 if at > 0 else -1, 0x28: (at + 1) % len(usable), 0x24: 0, 0x23: -1}[vk]].place
        return "moved"
    if vk in (0x25, 0x27) and not (vk == 0x27 and at >= 0 and usable[at].sub):  # Left, Right: along the bar
        bar = [e for e in _bar(hwnd) if "disabled" not in e.flags]
        here = next((i for i, e in enumerate(bar) if e.place == (_open.path[0] if _open.path else _open.mark)), 0 if _open.path else -1)
        e = bar[(here + (1 if vk == 0x27 else -1)) % len(bar)]
        if _open.levels and e.sub:
            return _choose_by_key(hwnd, [], e)
        _open = _State(hwnd, bar=True, mark=e.place, origin=_open.origin)
        return "moved"
    if vk in (0x0D, 0x27, 0x28) and usable:  # Enter; Right on an entry with a submenu; Down on the bar
        return _choose_by_key(hwnd, list(_open.path), usable[max(at, 0)]) if at >= 0 or not _open.levels else "no entry is marked"
    return ""


def press(hwnd: int, keys: list[list[int]]) -> tuple[int, str]:
    """Use up the keys at the start that are for a menu. Returns their number and what the last did."""
    used, did = 0, ""
    for vks in keys:
        now = _key(hwnd, vks)
        if not now:
            break
        used, did = used + 1, now
        if not is_open(hwnd):
            break  # a command was sent: the rest is for the program
    return used, did


# ------------------------------------------------------------ menus that a program has opened itself (a right click)

def popup(hwnd: int) -> int:
    """The innermost classic menu that a window has open, 0 if none."""
    return next((h for h in winapi.popups(hwnd) if winapi._class(h) == "#32768"), 0)


def click_popup(menu_window: int, x: int, y: int) -> str:
    """Choose the entry at this point of a classic menu that is open. Returns what it did."""
    done = ctypes.c_size_t()
    _send(menu_window, 0x01E1, 0, 0, 2, 3000, ctypes.byref(done))  # MN_GETHMENU
    menu = done.value
    for i in range(_count(menu)):
        r, info = wintypes.RECT(), MENUITEMINFO(cbSize=ctypes.sizeof(MENUITEMINFO), fMask=0x1 | 0x4 | 0x100)
        if not _u.GetMenuItemRect(wintypes.HWND(menu_window), wintypes.HMENU(menu), i, ctypes.byref(r)) \
                or not (r.left <= x < r.right and r.top <= y < r.bottom):
            continue
        _u.GetMenuItemInfoW(wintypes.HMENU(menu), i, True, ctypes.byref(info))
        if info.fType & 0x800:
            break  # a line
        if info.fState & 3:
            return "that entry is disabled"
        _u.PostMessageW(wintypes.HWND(menu_window), 0x01E5, i, 0)  # MN_SELECTITEM
        _u.PostMessageW(wintypes.HWND(menu_window), 0x0100, 0x27 if info.hSubMenu else 0x0D, 1)  # WM_KEYDOWN: Right, Enter
        return "opened its menu" if info.hSubMenu else "chosen"
    return "nothing is there"


def close_popup(hwnd: int) -> None:
    """Close the classic menus that a window has open."""
    for _ in range(6):
        h = popup(hwnd)
        if not h:
            break
        _u.PostMessageW(wintypes.HWND(h), 0x0100, 0x1B, 1)  # Escape
        for _ in range(20):
            time.sleep(0.02)
            if not _u.IsWindowVisible(wintypes.HWND(h)):
                break


# ------------------------------------------------------------ showing them

@functools.lru_cache(maxsize=8)
def _font(size: int):
    for name in ("msyh.ttc", "segoeui.ttf", "arial.ttf"):
        with contextlib.suppress(OSError):
            return ImageFont.truetype(name, size)
    return ImageFont.load_default()


def _shortcut(e: Entry) -> str:
    return next((f for f in e.flags if f not in ("collapsed", "expanded", "disabled", "on")), "")


def _lay_out(hwnd: int) -> None:
    """Give the open menus the places where Windows would show them."""
    vx, vy, vw, vh = winapi.virtual_screen()
    scale = (_u.GetDpiForWindow(wintypes.HWND(hwnd)) or 96) / 96
    font = _font(round(12 * scale))
    parent = next((e.rect for e in _bar(hwnd) if e.place == _open.path[0]), (0, 0, 0, 0))
    _open.boxes = []
    for n, level in enumerate(_open.levels):
        if n:
            parent = next((e.rect for e in _open.levels[n - 1] if e.place == _open.path[n]), parent)
        wide = max((font.getlength(e.name) + (font.getlength(_shortcut(e)) + 24 * scale if _shortcut(e) else 0) for e in level),
                   default=60)
        rows = level[-1].place + 1 if level else 1  # a line takes a third of a row, but that is not worth the trouble
        row = min(round(22 * scale), max(8, (vh - 8) // max(len(level), 1)))
        lines = rows - len(level)
        width, height = round(wide + 60 * scale), row * max(len(level), 1) + round(6 * scale) * max(lines, 0) + 8
        x, y = (parent[2] - 4, parent[1] - 4) if n else (parent[0], parent[3])
        x = max(vx, min(x if x + width <= vx + vw or not n else parent[0] - width + 4, vx + vw - width))
        y = max(vy, min(y, vy + vh - height))
        _open.boxes.append((x, y, x + width, y + height))
        top, before = y + 4, -1
        for e in level:
            top += round(6 * scale) * max(e.place - before - 1, 0)
            e.rect, before = (x, top, x + width, top + row), e.place
            top += row


def draw(img: Image.Image, hwnd: int, region: tuple[int, int, int, int]) -> None:
    """Draw the open menus into a picture of the window."""
    if not boxes(hwnd):
        return
    pen, scale = ImageDraw.Draw(img), (_u.GetDpiForWindow(wintypes.HWND(hwnd)) or 96) / 96
    font, shown = _font(round(12 * scale)), entries(hwnd)
    at = lambda rect: _moved(rect, (-region[0], -region[1]))
    for box in boxes(hwnd):
        pen.rectangle(at(box), fill=(249, 249, 249), outline=(150, 150, 150))
        for e in (e for e in shown if e.rect[0] == box[0] and box[1] <= e.rect[1] < box[3]):
            l, t, r, b = at(e.rect)
            if "focused" in e.flags or "expanded" in e.flags:
                pen.rectangle((l + 3, t, r - 3, b), fill=(204, 228, 247))
            ink, mid = ((150, 150, 150) if "disabled" in e.flags else (0, 0, 0)), (t + b) // 2
            pen.text((l + 28 * scale, mid), e.name, fill=ink, font=font, anchor="lm")
            if _shortcut(e):
                pen.text((r - 20 * scale, mid), _shortcut(e), fill=ink, font=font, anchor="rm")
            if "on" in e.flags:
                pen.text((l + 14 * scale, mid), "\u221a", fill=ink, font=font, anchor="mm")
            if e.sub:
                pen.text((r - 8 * scale, mid), "\u203a", fill=ink, font=font, anchor="rm")
