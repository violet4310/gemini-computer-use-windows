"""Dropping files on a folder in a folder window (File Explorer), without the mouse.

A real drag needs the real mouse: Windows asks all the time where it is. But what a drop does
is known, so the same is done with Windows' own file operation: the files are moved, or copied
if the folder is on another drive. Nothing is ever replaced: if a file of that name is there
already, nothing is done.
"""

from __future__ import annotations

import ctypes
import os
import threading
from ctypes import wintypes

from . import winapi

MOVE, COPY = 1, 2
# No progress window, a new name instead of replacing something, no questions, can be undone, no error boxes.
QUIETLY = 0x4 | 0x8 | 0x10 | 0x40 | 0x200 | 0x400


class FILEOP(ctypes.Structure):
    _fields_ = [("hwnd", wintypes.HWND), ("what", wintypes.UINT), ("source", ctypes.c_void_p), ("target", ctypes.c_void_p),
                ("flags", ctypes.c_ushort), ("aborted", wintypes.BOOL), ("mappings", ctypes.c_void_p), ("title", ctypes.c_void_p)]


def _selected(top: int, name: str) -> list[tuple[str, list[str], object]]:
    """(folder's title, paths of the selected files, the folder) for every tab of a folder window
    in which a file of this name is selected."""
    from comtypes.client import CreateObject

    windows, out = CreateObject("Shell.Application", dynamic=True).Windows(), []
    for i in range(windows.Count):
        try:
            w = windows.Item(i)
            if w is None or w.HWND != top:
                continue
            picked = w.Document.SelectedItems()
            picked = [picked.Item(n) for n in range(picked.Count)]
            if any(p.Name == name for p in picked):
                out.append((w.Document.Folder.Title, [p.Path for p in picked], w.Document.Folder))
        except Exception:  # noqa: BLE001 - not a folder window, or it is closing
            continue
    return out


def _operate(what: int, sources: list[str], target: str) -> bool:
    a = ctypes.create_unicode_buffer("\0".join(sources) + "\0")  # each path ends with a zero, the list with another
    b = ctypes.create_unicode_buffer(target + "\0")
    op = FILEOP(None, what, ctypes.addressof(a), ctypes.addressof(b), QUIETLY, False, None, None)
    return ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op)) == 0 and not op.aborted


def drop(top: int, name: str, onto: str) -> str:
    """Drop the selected files, one of which has this name, on a folder in the same list. Returns
    what was done, or "" if that takes the mouse. FileExistsError: names that are there already."""
    done: list[str] = []
    taken: list[str] = []

    def job():
        import comtypes

        comtypes.CoInitializeEx(comtypes.COINIT_APARTMENTTHREADED)
        try:
            tabs = _selected(top, name)
            if len(tabs) > 1:  # the title of the window is that of the tab in front
                tabs = [t for t in tabs if winapi._title(top).startswith(t[0])]
            if len({t[2].Self.Path for t in tabs}) != 1:
                return
            _, sources, folder = tabs[0]
            target = folder.ParseName(onto)
            target = target.Path if target is not None and target.IsFolder else ""
            if not os.path.isdir(target) or target in sources or not all(map(os.path.exists, sources)):
                return
            there = [os.path.join(target, os.path.basename(s)) for s in sources]
            taken.extend(os.path.basename(p) for p in there if os.path.exists(p))
            if taken:
                return
            drives = {os.path.splitdrive(os.path.realpath(p))[0].lower() for p in (*sources, target)}
            what = MOVE if len(drives) == 1 else COPY
            if _operate(what, sources, target) or any(map(os.path.exists, there)):
                n = sum(map(os.path.exists, there))
                done.append("%s %d of %d selected item%s" % (
                    "moved" if what == MOVE else "copied", n, len(sources), "s" if len(sources) > 1 else ""))
        finally:
            comtypes.CoUninitialize()

    t = threading.Thread(target=job, name="gcu-drop", daemon=True)
    t.start()
    t.join(60)
    if t.is_alive():
        return "it is still going on"
    if taken:
        raise FileExistsError(*taken)
    return done[0] if done else ""
