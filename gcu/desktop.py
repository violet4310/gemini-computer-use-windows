"""Desktop controller: observation, target lookup and actions.

Everything that touches the screen runs on one worker thread, so actions
never overlap and UI Automation (COM) stays on the thread that created it.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import difflib
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import comtypes

from . import apps, background, browser, clipboard, console, files, menus, reading, winapi
from .observe import (LISTED, OCR, UIA, Item, Snapshot, _norm, clear_part, describe, grab, merge, put_rows, reading_order,
                      see_through, with_popups, Layer, beside, in_layers, solid_part)
from .unseen import Unseen, held_back


# Apps with a control whose UI Automation children never end; they are read one element at a time.
LOOPING_APPS = {"mspaint.exe"}
ADMINS = ("\"%s\" runs as administrator. Windows lets normal programs neither read its controls nor click or type in it. "
          "Find another way, or ask the person to do this step.")


class ActionError(Exception):
    """An action could not be done; the message is shown to the model."""


class Desktop:
    def __init__(self, blocked_exes: set[str], log=print, ocr_scale: float = 1.5):
        self.blocked = {e.lower() for e in blocked_exes}
        self.log = log
        self.ocr_scale = ocr_scale
        self.last: Snapshot | None = None  # the newest look at the screen
        self.shown: Snapshot | None = None  # the newest one that the model got to see: its numbers count
        self._seen: Snapshot | None = None  # the same at the time the model asked for the current action
        self.work_hwnd = 0  # last window the model worked in (not the chat app)
        self._earlier: list[int] = []  # work windows before it, to go back to when it closes
        self._work_pid = 0  # its program
        self._before: set[int] | None = None  # windows open before the last background action
        self._began = 0.0  # when that action began
        self._person = (0, 0)  # the person's window and their last input at that time
        self._hit: Item | None = None  # the item the last target was resolved to
        self._field: Item | None = None  # the text field chosen by a background click
        self._keys_to = 0  # the text box or list that the last background click was in
        self._page_focus = False  # a web page has the focus where a background click put it
        self._clicked = 0.0  # when that was
        # The browser's own address bar or search bar was opened with a key. A name ("address", "search") means
        # that it was only chosen: the person is in another window of the browser (browser.py).
        self._in_bars: bool | str = False
        self._bar_text, self._bar_marked = "", False  # what was typed for it so far, and whether Ctrl+A came after that
        self._bar_was: str | None = None  # what the address bar showed before
        self._place = 0  # the place in the page that was found last
        self._list = None  # (window, list, entries) of a drop-down list that a click of the person closes
        self._programs: dict[int, set[int]] = {}  # the windows a program had open before the model's one
        self._lost = False  # the model's window was closed, and it has no other
        self._tried = None  # the last background action and what was on the screen before it
        self._apart = False  # the model worked in the background, not in the active window
        self._held = False  # an action is borrowing the person's focus and mouse
        self._keep = False  # the next step of do_steps needs them again
        self._no_page: set[int] = set()  # windows of a browser kind that list no page
        self._had_page: set[int] = set()  # and those that did
        self._owed = None  # (window, mouse position, program) to give back after borrowing
        self._popups: set[int] = set()  # the program's windows before the action
        self._timer: threading.Timer | None = None
        self.unseen = Unseen(log)  # windows that work without being seen
        self.uia: UIA | None = None
        self.ocr: OCR | None = None
        self.pause = winapi.PauseSwitch(on_change=lambda v, why: log("PAUSE %s (%s)" % ("on" if v else "off", why)))
        self._worker = 0  # id of the current worker thread
        self._reading = 0  # pid of the app whose controls are being read right now
        self._unreadable: set[int] = set()  # pids whose controls could not be read: OCR only
        self._new_pool()

    def _new_pool(self):
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="gcu-desktop", initializer=self._init)

    def drop_worker(self, pool) -> None:
        """Give up on a worker thread that is stuck (reading a frozen app's window can block
        for ever) and start a fresh one. guard() keeps the old thread from acting later."""
        if pool is self._pool:
            self.log("WORKER stuck: starting a new one")
            if self._reading:
                self._unreadable.add(self._reading)
                self._reading = 0
            self._new_pool()

    def _init(self):
        self._worker = threading.get_ident()
        comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
        self.uia = UIA()
        self.ocr = OCR(self.ocr_scale)

    async def call(self, fn, *args, limit: float = 90, **kw):
        """Run fn on the worker thread. Past limit seconds (counted from when fn starts, not
        while it queues) the worker is replaced and an ActionError tells the model."""
        while True:
            pool, started = self._pool, []

            def job():
                started.append(time.time())
                return fn(*args, **kw)

            fut = pool.submit(job)
            while not fut.done():
                await asyncio.sleep(0.02)
                if not started and pool is not self._pool and fut.cancel():
                    break  # it was queued behind a stuck job: use the new worker
                if started and time.time() - started[0] > limit:
                    self.drop_worker(pool)
                    raise ActionError(
                        "No answer after %d s: an app on the screen seems to be frozen. Observe again, or switch "
                        "to another window. Don't repeat the same action more than once." % limit)
            else:
                return fut.result()

    # ------------------------------------------------------------ windows

    def find_window(self, spec: str) -> winapi.WindowInfo:
        spec = spec.strip()
        wins = winapi.list_windows()
        m = re.fullmatch(r"[Ww](\d+)", spec)
        seen = self._seen or self.shown
        if m and seen is not None:
            i = int(m.group(1)) - 1
            if 0 <= i < len(seen.windows):
                hwnd = seen.windows[i].hwnd
                for w in wins:
                    if w.hwnd == hwnd:
                        return w
                raise ActionError("Window %s is no longer open. Call observe to get the current list." % spec)
        s = spec.lower()
        for test in (
            lambda w: w.title.lower() == s,
            lambda w: s in w.title.lower(),
            lambda w: w.exe.lower() in (s, s + ".exe"),
            lambda w: s in w.exe.lower(),
        ):
            hits = [w for w in wins if test(w)]
            if hits:
                return hits[0]
        names = "; ".join('"%s"' % w.title for w in wins[:15])
        raise ActionError("No open window matches \"%s\". Open windows: %s" % (spec, names))

    def _focus(self, w: winapi.WindowInfo) -> None:
        if not self._held:
            self.unseen.show(w.hwnd)
        if not winapi.focus_window(w.hwnd):
            raise ActionError("Could not bring \"%s\" to the front." % w.title)
        time.sleep(0.25)

    # ------------------------------------------------------------ work window
    # Approving a tool call, or a screenshot pasted into the chat by `look`,
    # makes Gemini the active window and can cover the work window. Every
    # observation and action first goes back to the window the model was
    # working in.

    def _is_blocked(self, hwnd) -> bool:
        return bool(hwnd) and winapi.process_name(winapi.window_pid(hwnd)).lower() in self.blocked

    def _set_work_window(self, hwnd: int) -> None:
        if hwnd and hwnd != self.work_hwnd:
            if self.work_hwnd:
                self._earlier = [h for h in self._earlier if h != self.work_hwnd][-9:] + [self.work_hwnd]
            self.work_hwnd, self._lost = hwnd, False
            self._work_pid = winapi.window_pid(hwnd)
            if self._work_pid not in self._programs:
                self._programs[self._work_pid] = {w.hwnd for w in winapi.list_windows() if w.pid == self._work_pid and w.hwnd != hwnd}
            self._field = self._list = None
            self._keys_to = 0
            self._page_focus = self._in_bars = False
            menus.close()

    def work_window(self) -> int:
        """The window the model works in. If it was closed: another one of the same program (a
        start-up picture makes way for the real window), unless the person had that open, or the
        one before it. If a dialog blocks it: the dialog."""
        u = winapi.user32
        open_ = lambda h: u.IsWindow(h) and u.IsWindowVisible(h)
        while self.work_hwnd and not open_(self.work_hwnd):
            theirs = self._programs.get(self._work_pid, set()) | {self.unseen.persons} if background.wanted() else set()
            find = lambda: next((w.hwnd for w in winapi.list_windows()
                                 if w.pid == self._work_pid and w.hwnd not in self._earlier and w.hwnd not in theirs), 0)
            other, started = find(), winapi.process_started(self._work_pid)
            known = any(open_(h) and winapi.window_pid(h) == self._work_pid for h in self._earlier)
            for _ in range(50 if started > time.time() - 60 and not known else 0):  # it is still starting
                if other or winapi.process_started(self._work_pid) != started:
                    break
                time.sleep(0.1)
                other = find()
            self.work_hwnd = other or (self._earlier.pop() if self._earlier else 0)
            self._work_pid = winapi.window_pid(self.work_hwnd) if self.work_hwnd else 0
            self._field, self._keys_to, self._page_focus, self._in_bars, self._list = None, 0, False, False, None
            self._lost = not self.work_hwnd
        return self._answering(self.work_hwnd)

    def _need_window(self) -> None:
        """Keys go to the active window if the model has none of its own, and that is the person's."""
        if background.wanted() and not self.work_window():
            raise ActionError("Not done: %s, and the active window is the person's. Open what you need (open_app) or name a window "
                              "(observe with window=...) first." % (
                                  "the window you worked in is closed" if self._lost else "you have no window to work in yet"))

    @staticmethod
    def _answering(hwnd: int) -> int:
        """The dialog that blocks a window, or else the window itself."""
        u = winapi.user32
        if hwnd and not u.IsWindowEnabled(hwnd):
            dialog = u.GetWindow(hwnd, 6) or 0  # GW_ENABLEDPOPUP
            if dialog and winapi.is_frame(dialog):
                dialog = u.GetWindow(dialog, 4) or 0  # GW_OWNER
            if dialog and dialog != hwnd and u.IsWindowVisible(dialog):
                return dialog
        return hwnd

    def remember_work_window(self) -> None:
        if background.wanted() and (self.work_window() or self._lost):
            return  # the active window is the person's, not the model's
        fg = winapi.foreground()
        if fg and not self._is_blocked(fg) and winapi.window_info(fg).title != winapi.APPROVAL_TITLE:
            self._set_work_window(winapi.top_level(fg))

    def back_to_work_window(self) -> str:
        if background.wanted():
            self._apart = True
            return ""
        h = self.work_window()
        chat, apart = self._is_blocked(winapi.foreground()), self._apart
        if not (chat or apart):
            return ""
        self._apart = False
        if h and h != winapi.top_level(winapi.foreground()):
            self.unseen.show(h)
            if winapi.focus_window(h):
                time.sleep(0.2)
                return "(%s, so I switched back to \"%s\" first.) " % (
                    "The chat app had the focus" if chat else "The person has left the computer", winapi.window_info(h).title)
        return ""

    # ------------------------------------------------------------ in the background
    # While the person uses the computer, the model works in its own window (background.py).
    # What the person cannot see anyway, because it is covered or minimized, works unseen
    # (unseen.py). Only what cannot be done that way borrows the focus and the mouse.

    def _show_behind(self, w: winapi.WindowInfo) -> None:
        """Make sure a window can be read and operated where it is."""
        # Browsers and Electron apps stop drawing while they are covered completely. WinForms and
        # Tk programs work on, but a click counts only where Windows finds their window.
        self.unseen.used(w.hwnd)
        cls = winapi._class(w.hwnd)
        page = winapi.shows_page(w.hwnd) and not cls.startswith(background.WPF)
        covered = (page or cls.startswith((background.WINFORMS, background.TK))) and winapi.fully_covered(w.hwnd)
        asleep = covered and page
        if cls.startswith(background.WPF) and winapi.top_level(winapi.foreground()) != w.hwnd:
            self.unseen.stay_behind(w.hwnd)
        if not (w.minimized or covered or w.hwnd in self.unseen):
            return
        new = w.hwnd not in self.unseen
        if self.unseen.hide(w.hwnd):
            if new:
                time.sleep(0.6)  # until it draws again
            return
        if w.minimized:  # it does not allow that (WPF programs): behind the others then
            winapi.show_behind(w.hwnd)
            time.sleep(0.4)
        if asleep:
            winapi.raise_quietly(w.hwnd)
            time.sleep(0.6)

    def _begin(self) -> None:
        """Before an action in the background: remember what is open and where the person is."""
        self._before, self._began = {w.hwnd for w in winapi.list_windows()}, time.time()
        fg = winapi.top_level(winapi.foreground())
        if fg and self._owed is None and not self.unseen.is_ours(fg):
            self._person = (fg, winapi.person_input())
        self.unseen.acted()

    def _keep_clear(self) -> None:
        """What the action opened or brought to the front must not get in the person's way."""
        if self._before is None or self._held or self._owed is not None:
            return
        person, used = self._person
        work = self.work_window()
        aside = work and (work in self.unseen or winapi.fully_covered(work))
        if winapi.person_input() == used:  # otherwise it may be something they opened
            for w in winapi.list_windows():
                if aside and w.hwnd not in self._before and w.hwnd not in self.unseen and not self._is_blocked(w.hwnd) \
                        and (w.pid == self._work_pid or winapi.process_started(w.pid) >= self._began - 0.1
                             or self.unseen.owns(w.hwnd)):
                    self.unseen.hide(w.hwnd)
            if work in self.unseen:
                for h in winapi.popups(work):
                    if h not in self.unseen:
                        self.unseen.hide(h)
        fg = winapi.top_level(winapi.foreground())
        if person and fg and fg != person and winapi.user32.IsWindow(person) and winapi.person_input() == used \
                and (fg in self.unseen or fg not in self._before or winapi.window_pid(fg) == winapi.window_pid(work)):
            winapi.focus_window(person)
        elif fg and fg == person and winapi.takes_no_keys(fg):
            winapi.hand_back(fg)

    def _settle(self, seconds: float) -> None:
        """Wait, and keep the person's screen as it was meanwhile."""
        end = time.time() + seconds
        while True:
            if background.wanted():
                self._keep_clear()
            left = end - time.time()
            if left <= 0:
                return
            time.sleep(min(left, 0.03))

    def _state(self):
        """What the last observation showed, to tell whether an action changed anything."""
        return [(it.kind, it.role, it.name, it.value, tuple(it.flags)) for it in self.last.items] if self.last else None

    def _in_vain(self, action) -> int:
        """How many times in a row did this very action change nothing? Then another way of
        doing it is tried."""
        now, n = self._state(), 0
        if self._tried is not None:
            last, seen, state, count = self._tried
            if last == action:
                n = count if seen is self.last else count + 1 if state == now else 0
        self._tried = (action, self.last, now, n)
        return n

    def _check_window(self, hwnd: int) -> None:
        if winapi.window_info(hwnd).title == winapi.APPROVAL_TITLE:
            raise ActionError("That is the sign-in approval box. Only the person at the computer may answer it.")
        self._check_rights(hwnd)
        if self._is_blocked(hwnd):
            raise ActionError("That is the chat app window. Clicking there is refused: you must not operate your own "
                              "chat or approve your own permission prompts. Observe another window first.")

    @staticmethod
    def _check_rights(hwnd: int) -> None:
        if winapi.is_admins(hwnd):
            raise ActionError("Not done. " + ADMINS % winapi.window_info(hwnd).title[:60])

    def _control_at(self, x: int, y: int) -> Item | None:
        """The control that the last target was, or that is at this point."""
        return self._hit if self._hit is not None and self._hit.kind == "ui" else self._item_at(x, y)

    def _within(self, item: Item) -> bool:
        """Was a row, a word or a point in a text box with several lines chosen, and not the box itself?
        Then the text cursor belongs there, and what is typed does not go to the end of the text."""
        return (self._hit is None or self._hit.kind == "text") and background.several_lines(item)

    def _whole_box(self) -> Item | None:
        """The text box with several lines that was itself the target. What is typed goes to its end."""
        it = self._hit
        return it if it is not None and (LISTED in it.flags or it.kind == "ui" and (
            background.several_lines(it) or background.takes_lines(it.el))) else None

    def _item_at(self, x: int, y: int) -> Item | None:
        """The smallest control at a point of the last observation."""
        if self.last is None:
            return None
        hits = [it for it in self.last.items if it.kind == "ui"
                and it.rect[0] <= x < it.rect[2] and it.rect[1] <= y < it.rect[3]]
        return min(hits, key=lambda it: (it.rect[2] - it.rect[0]) * (it.rect[3] - it.rect[1]), default=None)

    def _popup_at(self, top: int, x: int, y: int) -> int:
        """The menu, list or panel that a window has open at this point, or 0."""
        return next((h for h in winapi.popups(top) if _holds(h, x, y) and self.unseen.takes_mouse(h)
                     and not see_through(h, x, y)), 0)

    def _layers(self, top: int, region) -> list[Layer]:
        """The menus, lists and bubbles that a window has open, front to back."""
        found = []
        for h in winapi.popups(top):
            depth, up = 0, h
            while up and up != top and depth < 8:
                depth, up = depth + 1, winapi.owner(up)
            box = solid_part(h) if self.unseen.takes_mouse(h) else (0, 0, 0, 0)
            found.append((-depth, Layer(h, box, self.uia.elements(h, region))))
        return [layer for _, layer in sorted(found, key=lambda f: f[0])]

    def _click_behind(self, x: int, y: int, button: str, clicks: int) -> str:
        """Click in the background. Returns how it was done, or "" if it takes the real mouse."""
        if self.last is None or self.last.window is None:
            return ""
        hwnd = self.last.window.hwnd
        self._check_window(hwnd)

        popup = self._popup_at(hwnd, x, y)
        if popup and self._hit is not None and self._hit.hwnd == hwnd:
            popup = 0  # it has come up since the model chose something that is now under it
        if not popup and not _holds(hwnd, x, y):
            return ""  # the taskbar, another window ...
        self._show_behind(winapi.window_info(hwnd))
        self._begin()
        self._field, self._page_focus, self._in_bars, self._list = None, False, False, None
        if button == "left" and popup and winapi._class(popup) == "#32768":
            return self._menu_did(menus.click_popup(popup, x, y))
        if button == "left" and not popup and menus.on_bar(hwnd, x, y):
            return self._click_menu(hwnd, x, y)
        vain = self._in_vain(("click", hwnd, x, y, button, clicks))
        item = self._control_at(x, y)
        self._keys_to = self._keys_of(hwnd, item, x, y)
        if button == "left" and not popup and background.is_address(self.uia, hwnd, item) and self._beside_browser(hwnd):
            self._choose_bar("address")
            return "in the background; type_text now fills the address bar"
        # Three ways: the control's own action, a posted click, the real mouse. In a web page the click comes first:
        # some of what a page does depends on where the mouse is, or on a movement of it.
        page = item is not None and not popup and button == "left" and clicks == 1 and self._takes_clicks(hwnd, item)
        if page and not vain and not background.is_field(self.uia, item) and item.role != "ComboBox" \
                and background.is_there(self.uia, self._page_of(item), item):
            if item.role == "Link" and background.beside_person(hwnd):  # with a new tab the window would come to the front
                with held_back(hwnd):
                    was, end = winapi._title(hwnd), time.time() + 0.35
                    self._post_click(hwnd, x, y)
                    while winapi._title(hwnd) == was and time.time() < end:
                        time.sleep(0.01)
                    time.sleep(0.05)
            else:
                self._post_click(hwnd, x, y)
            return "in the background"
        if item is not None and button == "left" and (not vain or page and vain == 1):
            if clicks == 1 and item.role != "ComboBox" and background.is_field(self.uia, item) and not self._within(item):
                self._field = item
                if popup or not self._takes_clicks(hwnd, item):
                    return "in the background; type_text now fills this field"
                self._post_click(hwnd, x, y)  # a page may open a calendar or suggestions now
                return "in the background; type_text now fills this field"
            # A list in a web page closes again at once unless the page has the focus, which a posted click gives it.
            # An entry of an open list is clicked in the list's own window: that closes the list and tells the program.
            # A WPF program keeps what was typed into a field only once the focus has moved on, as it does with a click.
            # Its links look for the real mouse when they are clicked.
            wpf = background.is_wpf(popup or hwnd)
            post = item.role == "ComboBox" and background.web_view(hwnd, x, y) \
                or item.role == "ListItem" and popup and not wpf and background.takes_messages(popup, x, y) \
                or wpf and background.takes_messages(popup or hwnd, x, y) and item.role not in ("ComboBox", "MenuItem", "Link") \
                and (clicks == 2 or item.role not in ("TreeItem", "DataItem") or item.label is not None) \
                or item.role in ("ListItem", "TreeItem", "DataItem", "TabItem") and background.better_clicked(popup or hwnd, x, y) \
                or bool(item.box) or winapi._class(hwnd) == background.TK  # its buttons only look like those of Windows
            if clicks == 1 and not post and background.press(self.uia, item):
                if popup and item.role == "ListItem":
                    background.close_list(self.uia, self.last.items)
                return "in the background" + ("; if it only reacts to the mouse resting on it, call do_steps with \"hover [%d]\""
                                              % item.id if page and vain else "")
            if clicks == 2 and (not post or background.is_file_list(hwnd, x, y)) and background.open_item(self.uia, item):
                return "in the background"
        if item is not None and item.role == "ComboBox" and self._shares_browser(hwnd):
            return ""  # its list would close again at once
        if vain < 2 and background.takes_messages(popup or hwnd, x, y):
            if not vain:  # no action of its own, so this is the second way already
                self._tried = self._tried[:3] + (1,)
            self._post_click(popup or hwnd, x, y, button, clicks)
            if background.is_browser(hwnd) and background.beside_person(hwnd) and item is not None and background.is_list(item.el):
                self._list = (hwnd, item, background.entries(self.uia, item.el))
            return "in the background; if nothing changed, repeat it once and the real mouse is used"
        return ""

    def _choose_again(self, target: str) -> str:
        """The list that the model has opened closes with the person's next click in another window of the same
        browser. If the model now wants one of its entries: open it once more and choose in one go."""
        if self._list is None or not target or not background.wanted():
            return ""
        (top, item, names), m = self._list, re.fullmatch(r"[\[#]?\s*(\d+)\s*\]?", target.strip())
        seen = self._seen or self.shown
        if m:
            entry = next((i for i in seen.items if i.id == int(m.group(1))), None) if seen is not None else None
            name = entry.name if entry is not None and entry.role == "ListItem" else ""
        else:
            name = target
        if names:
            name = next((n for n in names if n and _norm(n) == _norm(name)), "")
        elif seen is None or any(_norm(name) in _norm(i.name) for i in seen.items):  # it closed before its entries were read
            name = ""
        if not name or top != self.work_window() or background.is_open(self.uia, item.el):
            return ""
        self._list = None
        return self._choose(top, item, name)

    def hover(self, target="", x=None, y=None) -> str:
        """Let the mouse rest on something without a click: some menus and hints only show then."""
        self.guard()
        moved = self.back_to_work_window()
        px, py, desc = self.resolve(target, x, y)
        top = self.last.window.hwnd if self.last is not None and self.last.window is not None else 0
        if not background.wanted():
            self._check_point(px, py)
            winapi.move(px, py)
            return moved + "The mouse rests on %s." % desc
        view = background.web_view(top, px, py) if winapi.top_level(winapi.foreground()) != top else 0
        if not view:
            raise ActionError("While the person uses the computer, the mouse can rest only on things in a web page or in an app "
                              "that is made like one.")
        self._check_window(top)
        self._show_behind(winapi.window_info(top))
        self._begin()
        background.rest(view, px, py)
        return moved + "The mouse rests on %s, in the background." % desc

    def _click_menu(self, hwnd: int, x: int, y: int) -> str:
        """Click an entry of a classic menu bar or of a menu that is listed as open (menus.py)."""
        try:
            did = menus.click(hwnd, x, y)
        except menus.Unreadable:  # the program draws its menus itself: they have to be opened
            menus.close()
            return ""
        return self._menu_did(did)

    def _menu_did(self, did: str) -> str:
        if did.startswith(("that entry", "nothing", "no entry")):
            raise ActionError("Not done: %s." % did)
        return "in the background" + ("; " + did if did != "chosen" else "")

    def _findable(self, hwnd: int, x: int, y: int):
        """Most programs ask Windows which window is at the point of a click; browsers do not."""
        return contextlib.nullcontext() if background.web_view(hwnd, x, y) else self.unseen.solid()

    def _polite(self, hwnd: int, pause: float = 0) -> None:
        """Not between the keys of a person who types in another window of the same program."""
        if background.beside_person(hwnd) and not background.between(hwnd, pause):
            raise ActionError("Not done: the person is busy typing or dragging in another window of this program, and this would "
                              "get in their way. Wait a few seconds (observe with wait_seconds=5), then repeat it.")

    def _post_click(self, hwnd: int, x: int, y: int, button: str = "left", clicks: int = 1) -> None:
        self._polite(hwnd)
        times = 1
        if background.is_wpf(hwnd):
            hwnd = self._popup_at(hwnd, x, y) or hwnd
            self.unseen.keep_front(1)  # when a menu or a list closes, it may bring itself to the front
            text = self._item_at(x, y) if button == "left" and clicks == 1 else None
            if text is not None and background.several_lines(text) and not background.has_focus(text):
                times = 2  # the code editor of Visual Studio and PowerShell ISE only takes the focus with the first
        elif background.web_view(hwnd, x, y) not in (0, hwnd):
            self.unseen.keep_front(1)  # the page asks for the focus, which may bring its program to the front
        for n in range(times):
            if n:
                time.sleep(winapi.user32.GetDoubleClickTime() / 1000 + 0.05)  # or else it marks a word
            with self.unseen.within_reach(hwnd, x, y) if background.is_popup(hwnd) else self._findable(hwnd, x, y):
                background.post_click(hwnd, x, y, button, clicks)
                background._handled(background.web_view(hwnd, x, y) or hwnd)
        self._page_focus, self._in_bars, self._clicked = True, False, time.time()

    # ------------------------------------------------------------ the keyboard

    def _shares_browser(self, hwnd: int) -> bool:
        """Is the person in another window of the same program with web pages in it? A posted click then
        brings this window forward for a moment, and with that its page loses the focus that keys need.
        Not so in a browser (background.as_active)."""
        front = winapi.top_level(winapi.foreground())
        return front != hwnd and winapi.window_pid(front) == winapi.window_pid(hwnd) and bool(winapi.web_views(hwnd)) \
            and not background.is_browser(hwnd)

    def _in_own_bar(self, top: int, field: Item) -> bool:
        """Does this field belong to the browser itself: its address bar, its search bar, a bubble?"""
        return not self._in_page(field) or bool(self._popup_at(top, *field.center))

    def _wake_page(self, top: int) -> None:
        """Keys go to a page only where it has the focus, and it may never have had it, or have lost it."""
        if background.is_browser(top) and self._field is None and (not background.beside_person(top) or not self._in_bars and (
                not self._page_focus or self.unseen.unfocused.get(top, 0) > self._clicked)):
            background.focus_page(self.uia, top)

    # ------------------------------------------------------------ the browser's own keys and bars (browser.py)

    def _beside_browser(self, top: int) -> bool:
        """Is the person in another window of the browser that this window belongs to?"""
        return background.beside_person(top) and browser.is_known(self.uia, top)

    def _choose_bar(self, bar: str) -> None:
        self._in_bars, self._bar_text, self._bar_was, self._field, self._page_focus = bar, "", None, None, False
        self._bar_marked = False

    def _own_keys(self, top: int, keys: list[list[int]]) -> tuple[int, str]:
        """The browser's own shortcuts while the person is in another window of the same browser. Returns how many
        of the keys are done, and what there is to say about them."""
        said = ""
        for n, k in enumerate(keys):
            key, bar = frozenset(k), self._in_bars
            if bar == "address" and k == [0x0D] and self._bar_text:
                said = " " + self._open_address(top)
            elif bar == "search" and self._bar_text and key in browser.ONWARD | browser.BACK:
                said = " " + self._search(1 if key in browser.ONWARD else -1)
            elif isinstance(bar, str) and k == [0x1B]:
                if self._bar_was is not None:
                    browser.fill_bar(self.uia, top, self._bar_was)
                self._in_bars, said = False, ""
            elif isinstance(bar, str) and k == [0x11, 0x41]:  # Ctrl+A
                self._bar_marked = True
            elif isinstance(bar, str) and k in ([0x08], [0x2E]):  # Backspace, Delete
                self._bar_text = "" if self._bar_marked else self._bar_text[:-1] if k == [0x08] else self._bar_text
                self._bar_marked = False
            elif isinstance(bar, str) and k == [0x11, 0x56]:  # Ctrl+V
                said = " " + self._type_in_bar(top, clipboard.to_paste(), False, False)
            elif bar == "address" and k == [0x11, 0x43] and (self._bar_text or browser.url(self.uia, top)):  # Ctrl+C
                clipboard.copy(self._bar_text or browser.url(self.uia, top))
                said = " Copied the address: %s" % (self._bar_text or browser.url(self.uia, top))[:200]
            elif not self._beside_browser(top):
                return n, said
            else:  # an editor in the page makes its own use of most of these keys
                at = background.focused(self.uia, top) if self._page_focus else None
                own = background.is_text(at) and background.is_editor(self.uia, at)
                number = browser.number(top, key, own)
                if number:
                    self._show_behind(winapi.window_info(top))
                    self._polite(top)
                    self._begin()
                    browser.command(top, number)
                    self._field, self._page_focus, self._in_bars, said = None, False, False, ""
                    if number == browser.NEW_TAB:
                        self._choose_bar("address")
                        said = " Its address bar takes what you type next."
                    self._settle(0.5)
                elif key in browser.ADDRESS or key in browser.ALSO_ADDRESS and not own:
                    self._choose_bar("address")
                    said = " The address bar takes what you type next."
                elif key in browser.SEARCH and not own:
                    self._choose_bar("search")
                    said = " Type what to look for next: the page is searched for it without the search bar, which does not show."
                else:
                    return n, said
        return len(keys), said

    def _type_in_bar(self, top: int, text: str, press_enter: bool, replace: bool) -> str:
        """Type into a bar that was only chosen."""
        self._bar_text = (("" if replace or self._bar_marked else self._bar_text) + text).rstrip("\r\n")
        self._bar_marked = False
        if self._in_bars == "search":
            return self._search(0)
        if press_enter or text.endswith("\n"):
            return self._open_address(top)
        was = browser.fill_bar(self.uia, top, self._bar_text)
        self._bar_was = was if self._bar_was is None else self._bar_was
        return "Typed \"%s\" into the address bar, in the background. Press enter to open it." % self._bar_text[:60]

    def _open_address(self, top: int) -> str:
        """Open what was typed for the address bar."""
        self._show_behind(winapi.window_info(top))
        self._polite(top)
        self._begin()
        if self._bar_was is not None:
            browser.fill_bar(self.uia, top, self._bar_was)
        what = browser.go(self.uia, top, self._bar_text)
        if not what:
            with self._borrowed():
                self._for_real()
                winapi.press_combo("enter")
        self._field, self._page_focus, self._in_bars = None, False, False
        return "Opened the address." if not what else "Searched for \"%s\" in a new tab, in the background." % what[2:] \
            if what.startswith("? ") else "Opened %s in a new tab, in the background." % what

    def _search(self, step: int) -> str:
        """Scroll to a place in the page that holds the text typed for the search bar."""
        self._begin()
        pages = [i for i in self.snapshot(use_ocr=False).items if i.role == "Document" and i.el is not None]
        page = max(pages, key=lambda i: (i.rect[2] - i.rect[0]) * (i.rect[3] - i.rect[1]), default=None)
        found = browser.places(self.uia, page.el, self._bar_text) if page is not None else []
        if not found:
            return "\"%s\" was not found in this page." % self._bar_text
        self._place = (self._place + step) % len(found) if step else 0
        el = found[self._place]
        background.into_view(self.uia, Item(0, "ui", "Text", "", (0, 0, 0, 0), el=el))
        r = el.CurrentBoundingRectangle
        return "\"%s\" was found %d times in the page. Number %d is in view now, at (%d,%d): \"%s\". Enter goes on to the next." % (
            self._bar_text, len(found), self._place + 1, (r.left + r.right) // 2, (r.top + r.bottom) // 2, (el.CurrentName or "")[:80])

    def _for_real(self) -> None:
        """A bar that was only chosen, but now it takes the real keyboard: open it."""
        bar, self._in_bars = self._in_bars, self._in_bars and True
        if isinstance(bar, str):
            self._check_keyboard_target()
            winapi.press_combo("ctrl+f" if bar == "search" else "ctrl+l")
            time.sleep(0.3)
            if self._bar_text:
                winapi.type_unicode(self._bar_text)
                if bar != "search":
                    winapi.press_combo("delete")  # it completes what is typed there

    def _keys_of(self, top: int, item: Item | None = None, x: int = 0, y: int = 0) -> int:
        """The text box, list or web page at a point that takes posted keys (0 = none is known)."""
        view = background.web_view(top, x, y)
        if view:
            return view if view != top else 0
        own = 0
        with contextlib.suppress(Exception):
            own = item.el.CurrentNativeWindowHandle or 0
        for h in (own, background._child_at(top, x, y)):
            if h and h != top and background.takes_keys(h):
                return h
        return background.island(top, x, y) if item is not None and background.is_field(self.uia, item) else 0

    def _key_window(self, vks: list[int] | None = None) -> int:
        """The window that keys can be posted to, or 0 if it takes the real keyboard."""
        top = self.work_window()
        if not top or winapi.top_level(winapi.foreground()) == top:  # the person is in it: real keys reach it
            return 0
        menu = menus.popup(top)
        if menu:
            return menu
        if winapi._class(top).startswith(background.CHROMIUM):
            if background.is_browser(top) and background.beside_person(top):  # then only its page takes keys
                return 0 if self._in_bars or self._field is not None and self._in_own_bar(top, self._field) else top
            return top if self._field is not None else background.browser_keys(top)
        view = self._view_with_focus(top)
        if view:
            return view if not self._shares_browser(top) else 0
        if winapi._class(top) == background.TK:  # any of its windows takes the keys for the field that has the focus
            return next(iter(winapi.children(top)), 0)
        if background.is_wpf(top) and background.beside_person(top):
            return 0
        if winapi._class(top) == background.PAINT:
            return background.paint_site(top)
        now = winapi.focus_in(top)
        if now and winapi.top_level(now) == top and background.takes_keys(now):
            return now
        page = top if winapi._class(top) == "ConsoleWindowClass" else background.wps_page(top)
        if page or background.is_wpf(top):
            return page or top
        if self._keys_to and winapi.user32.IsWindowVisible(self._keys_to) and winapi.top_level(self._keys_to) == top:
            return self._keys_to
        boxes = background.editors(top)
        if len(boxes) == 1:
            return boxes[0]
        if vks in ([0x0D], [0x1B]) and winapi._class(top) == "#32770":  # Enter and Escape of a dialog
            return top
        return background.file_list(top) if winapi._class(top) == background.EXPLORER else 0

    def _view_with_focus(self, top: int) -> int:
        """The page in a program's window that has the focus there, or the field that was chosen. 0 if none has."""
        if not winapi.web_views(top):
            return 0
        if self._field is not None:
            return background.web_view(top, *self._field.center)
        if self._page_focus and self._keys_to:
            return self._keys_to if winapi._class(self._keys_to).startswith(background.CHROMIUM) else 0
        with contextlib.suppress(Exception):  # nothing has the focus
            r = background.focused(self.uia, top).CurrentBoundingRectangle
            return background.web_view(top, (r.left + r.right) // 2, (r.top + r.bottom) // 2)
        return 0

    def _one_for_all(self, top: int) -> bool:
        """Does one window take the keys for all the fields in it?"""
        return winapi._class(top).startswith((background.CHROMIUM, background.TK, background.WPF, "Qt5")) \
            or bool(self._view_with_focus(top))

    def _enter(self, top: int, x: int, y: int) -> bool:
        """Give the field, or the cell of a table, at this point the focus within its program, as a
        click there does. False if that takes the real mouse."""
        h = self._keys_to
        if winapi._class(h).startswith("Windows.UI.Input.InputSite."):  # a terminal: there is nowhere else to type
            return True
        if background.is_site(h) and self._field is not None:
            if not self._page_focus or winapi.focus_in(top) != h:
                self._show_behind(winapi.window_info(top))
                self._begin()
                self._page_focus = background.into_island(self.uia, top, h, self._field)
            return self._page_focus
        clicked = background.takes_messages(top, x, y)
        if not clicked and not (h and (self._field is not None or background.is_edit(h))):
            return False
        self._show_behind(winapi.window_info(top))
        self._begin()
        if clicked:
            self._post_click(top, x, y)
            time.sleep(0.15)
        elif winapi.focus_in(top) != h:
            background._focus_inside(h)
        now = winapi.focus_in(top)
        return background.is_wps(top) or now == h or clicked and bool(now) and background.takes_keys(now)

    def _in_page(self, item: Item | None) -> bool:
        """Is this inside a web page (or an app made like one), not in the browser's own bars?"""
        return item is None or self._page_of(item) is not None

    def _page_of(self, item: Item) -> Item | None:
        x, y = item.center
        return next((it for it in reversed(self.last.items) if it.role == "Document" and it.el is not None
                     and it.rect[0] <= x < it.rect[2] and it.rect[1] <= y < it.rect[3]), None)

    def _takes_clicks(self, top: int, field: Item) -> bool:
        """Can a posted click give this field of a web page the focus? Many pages act on that."""
        return bool(background.web_view(top, *field.center)) and self._in_page(field) and not self._shares_browser(top) \
            and winapi.top_level(winapi.foreground()) != top and not self._popup_at(top, *field.center)

    def _focus_page_field(self, top: int, takes: int, replace: bool = False) -> int:
        """The field was only chosen so far. Where one window takes the keys for all its fields
        (web pages, dialogs of WPS Office), they need the window's own focus in it. Returns the
        window that takes them now."""
        field = self._field
        if field is not None and (takes == top or winapi._class(takes).startswith(background.CHROMIUM)):
            if not self._page_focus:
                self._post_click(background.is_browser(top) and self._popup_at(top, *field.center) or top, *field.center)
                time.sleep(0.1)
            self._field, self._page_focus = None, True
            if background.is_browser(top):  # its search bar and its bubbles are windows of their own
                takes = background.browser_keys(top)
            if not replace and self._to_end(field):
                background.post_combo(takes, winapi.parse_combo(self._to_end(field)))
        return takes

    def _to_end(self, field: Item) -> str:
        """The keys that take the text cursor to the end of a field that was clicked: that may have
        put it in the middle of its text."""
        if background.takes_lines(field.el):
            return "ctrl+end"
        if field.role not in ("Edit", "ComboBox", "Spinner") or not background.value_of(self.uia, field) or background.is_list(field.el):
            return ""
        return "ctrl+end" if background.several_lines(field) else "end"

    def _console_at(self, x: int, y: int) -> int:
        """The classic console whose text is at this point, or 0. A click there only starts marking
        text, which halts the program, and a right click pastes."""
        if background.wanted():
            top = self.last.window.hwnd if self.last is not None and self.last.window is not None else 0
        else:
            top = winapi.window_at(x, y)
        text = top and winapi._class(top) == "ConsoleWindowClass" and winapi.in_client_area(top, x, y)
        return top if text and not console.takes_mouse(winapi.window_pid(top)) else 0

    def _to_console(self, keys: list) -> bool:
        """In a classic console keys go straight into its input. False if the work window is none,
        or if it does not take these keys."""
        top = self.work_window()
        if not top or winapi._class(top) != "ConsoleWindowClass" or None in keys or self._owed is not None:
            return False
        self._check_window(top)
        if background.wanted():
            self._show_behind(winapi.window_info(top))
            self._begin()
        else:
            self.back_to_work_window()
            if winapi.top_level(winapi.foreground()) != top:
                return False  # a program that was started from it has come to the front
        return console.send(winapi.window_pid(top), keys)

    def _type_behind(self, text: str, press_enter: bool, replace: bool, field: Item | None = None) -> str:
        """Type with posted keys. Returns what was done, or "" if it takes the real keyboard. With
        a field, which has the focus of its program already, the text goes to the end of it."""
        top = self.work_window()
        h = self._key_window() if self._owed is None else 0
        if not h:
            return ""
        self._check_window(top)
        self._show_behind(winapi.window_info(top))
        if self._in_vain(("type", h, text, press_enter, replace)):
            return ""
        self._polite(top, 0.5)
        self._begin()
        seen = field if field is not None else self._field
        self._wake_page(top)
        h = self._focus_page_field(top, h, replace)
        if background.hides_text(self.uia, top, h):
            raise ActionError("That is a password field. Do not type passwords: ask the person to type it themselves.")
        with background.awake(h):
            to_end = field is not None and winapi._class(h).startswith((background.CHROMIUM, background.WPF))
            if (replace or field is not None) and background.mark(h, replace) or field is not None and background.is_cell(field):
                pass  # what is typed into a cell replaces what it held
            elif (replace or to_end) and not (  # Ctrl+A or Ctrl+End
                    background.takes_shortcuts(h) and background.post_combo(h, [0x11, 0x41 if replace else 0x23])):
                return ""
            if replace and not text:
                background.post_combo(h, [0x2E])  # Delete
            if background.better_pasted(self.uia, top, text, seen):
                body = text.rstrip("\r\n")
                done = background.paste(self.uia, h, body) and background.post_text(h, text[len(body):])
            else:
                rest = self._start(top, text, lambda s: background.post_text(h, s), lambda: background.post_combo(h, [0x11, 0x23]))
                done = background.post_text(h, rest)
            if not done:
                raise ActionError("The window does not answer, so the text may not have arrived. Observe before typing again.")
            if winapi._class(h).startswith(background.CHROMIUM):
                # The address bar completes what is typed there with a page that was visited once.
                background.post_combo(h, [0x2E]) if background.in_address(self.uia, top) else background.stir(h)
            if press_enter and seen is not None and text and background.is_browser(top) and background.beside_person(top):
                now, last = self._holds(seen, text), text.rstrip().rpartition("\n")[2][-20:]
                if now is not None and last not in now:
                    raise ActionError("Not done: the person clicked in another window of the same browser at that moment, so the text "
                                      "did not arrive as it should. The field now holds \"%s\". Repeat it with replace." % _excerpt(now, text))
            if press_enter:  # the first letter may have opened a text box, in a table for example
                background.post_combo(self._key_window([0x0D]) or h, [0x0D])
        shown = text if len(text) <= 60 else text[:57] + "..."
        now = self._holds(seen, text) if seen is not None and not press_enter else None
        return "Typed %d characters (\"%s\")%s in the background.%s" % (
            len(text), shown, " and pressed Enter" if press_enter else "",
            "" if now is None else " The field now holds \"%s\"." % _excerpt(now, text))

    def _start(self, top: int, text: str, put, to_end) -> str:
        """Type the first letter where that can be told, and return the rest. If the letter does not
        arrive, nothing can be typed at this place, and the text goes to the end instead."""
        read = background.code_editor(self.uia, top) if background.is_wpf(top) and text and text[0].isprintable() else None
        if read is None:
            return text
        before, end = read(), time.time() + 0.4
        put(text[0])
        while time.time() < end:
            if read() != before:
                return text[1:]
            time.sleep(0.05)
        to_end()
        return text

    def _holds(self, field: Item, typed: str) -> str | None:
        """What a field holds after something was typed. Web pages report the new text a moment later."""
        last = typed.rstrip().rpartition("\n")[2][-20:]
        for _ in range(15):
            time.sleep(0.08)
            now = background.value_of(self.uia, field)
            if now is None or last in now:
                break
        return now

    # Browser shortcuts that move the focus out of the page. While the person is in another window of the
    # same browser, that takes the real keyboard.
    _OUT_OF_PAGE = {(0x11, 0x4C), (0x11, 0x46), (0x11, 0x54), (0x11, 0x4E), (0x11, 0x4B), (0x11, 0x45), (0x75,), (0x7B,)}

    def _press_behind(self, combos: list[str], times: int) -> str:
        """Press keys with posted messages. Returns what was done, or "" if it takes the real keyboard."""
        top = self.work_window()
        if not top or self._owed is not None:  # the window has the real focus just now
            return ""
        keys = [winapi.parse_combo(c) for c in combos]
        if any(v in (0x5B, 0x5C) for k in keys for v in k):  # the Windows key
            return ""
        self._check_window(top)
        try:
            used, did = menus.press(top, keys * times)
        except menus.Unreadable:
            menus.close()
            return ""
        if used:
            self._begin()
            did = self._menu_did(did)
            rest = (combos * times)[used:]
            if not rest:
                return "Pressed %s%s %s." % (" then ".join(combos), " x%d" % times if times > 1 else "", did)
            self._settle(0.5)
            return self.press_keys(" ".join(rest))
        menus.close()
        if keys == [[0x12, 0x73]]:  # Alt+F4
            self._begin()
            if background.is_wps(top):  # it would bring its next window to the front
                self.unseen.keep_front(3)
            winapi.user32.PostMessageW(top, 0x0112, 0xF060, 0)  # WM_SYSCOMMAND, SC_CLOSE
            return "Asked the window to close, in the background."
        if keys == [[0x1B]] and background.close_menus(self.uia, top):
            return "Closed the menu, in the background."
        used, said = self._own_keys(top, keys * times)
        if used:
            rest = (combos * times)[used:]
            return self.press_keys(" ".join(rest)) if rest else "Pressed %s%s in the background.%s" % (
                " then ".join(combos), " x%d" % times if times > 1 else "", said)
        if isinstance(self._in_bars, str):
            return ""
        chromium = winapi._class(top).startswith(background.CHROMIUM)
        explorer = winapi._class(top) == background.EXPLORER
        alt = [k for k in keys if 0x12 in k and 0x11 not in k]
        arrows, letters = (0x25, 0x26, 0x27, 0x28, 0x0D), range(0x30, 0x5B)
        if any(len(k) != 2 or not (k[1] in arrows and (chromium or explorer) or background.is_wpf(top) and (
                k[1] in arrows or k[1] in letters)) for k in alt):
            return ""  # a menu's letter; elsewhere only Alt with an arrow key or Enter is known to work
        out = background.is_browser(top) and any(tuple(k) in self._OUT_OF_PAGE for k in keys)
        if background.beside_person(top) and (out or background.is_browser(top) and any(frozenset(k) in browser.REAL for k in keys)):
            self._in_bars = True
            return ""
        if self._field is not None and not self._one_for_all(top) and not self._enter(top, *self._field.center):
            return ""
        first = self._key_window(keys[0])
        if not first or any(len(k) > 1 for k in keys) and not background.takes_shortcuts(first):
            return ""
        self._show_behind(winapi.window_info(top))
        if self._in_vain(("keys", top, tuple(combos), times)):
            return ""
        self._polite(top, 0.5)
        self._begin()
        self._wake_page(top)
        self._focus_page_field(top, first)
        terminal, notes = winapi._class(top) == "CASCADIA_HOSTING_WINDOW_CLASS", []
        for n in range(times):
            for k in keys:
                h = self._key_window(k)  # a key can move the focus, or open or close a text box
                with background.awake(h) if h else contextlib.nullcontext(), clipboard.around_keys(k, terminal) as said:
                    if not h or not background.post_combo(h, k):
                        raise ActionError("Pressed only a part of the keys: the window changed. Observe before going on.")
                notes += said
                self._keep_clear()
        if not self._one_for_all(top):
            self._field = None  # Tab, say, has moved on to the next one
        if background.is_browser(top):
            self._in_bars = out or self._in_bars and keys[-1] not in ([0x0D], [0x1B])
            if out:
                self._settle(0.5)  # until the bar is open and takes the next keys
            if any(len(k) > 1 and (k[-1] in (0x09, 0x21, 0x22, 0x57) or 0x31 <= k[-1] <= 0x39) for k in keys):
                self._page_focus = False  # another tab: nothing in it has been clicked yet
        return "Pressed %s%s in the background.%s" % (" then ".join(combos), " x%d" % times if times > 1 else "", "".join(notes))

    @contextlib.contextmanager
    def _borrowed(self, brief: bool = False):
        """Bring the work window to the front for an action that needs the real mouse or
        keyboard, then give the person's window and mouse position back (unless the action
        opened a menu or a dialog, which would close again; not looked for with brief)."""
        if self._held or not background.wanted():
            yield
            return
        h = self.work_window()
        pid = winapi.window_pid(h) if h else 0
        if self._timer:
            self._timer.cancel()
        if self._owed is None and not background.between(0, 0.7):  # not between the person's keys
            raise ActionError("Not done: this takes the mouse or the keyboard for a moment, and the person is using them without "
                              "a pause. Wait a few seconds (observe with wait_seconds=5), then repeat it.")
        self._begin()
        if self._owed is None:
            self._owed = (self._person[0], winapi.cursor_pos(), pid)
        self._popups = winapi.process_windows(pid) if pid else set()
        self._held = self.unseen.borrowed = True
        try:
            if h and h != self._person[0] and h not in self.unseen and winapi.fully_covered(h):
                self.unseen.hide(h)  # they do not see it now and need not see it for this
            with self.unseen.solid():
                if h and h != winapi.foreground():
                    self._focus(winapi.window_info(h))
                field, self._field = self._field, None
                if field is not None:
                    fx, fy = field.center
                    self._check_point(fx, fy)
                    winapi.click(fx, fy)
                    time.sleep(0.15)
                    if self._to_end(field):
                        winapi.press_combo(self._to_end(field))
                yield
        finally:
            self._held = False
            if brief:
                time.sleep(0.15)
            self._give_back(brief)

    def _give_back(self, late: bool = False) -> None:
        """Return the focus and the mouse to the person. If the action just opened a menu or
        a text field in place (a file name, a table cell), which would close again, wait for
        the next action, or for half a minute."""
        if self._timer:
            self._timer.cancel()
            self._timer = None
        if self._owed is None or self._held or (self._keep and not late):
            return
        fg, cursor, pid = self._owed
        if not late:
            time.sleep(0.15)
            now = winapi.process_windows(pid) if pid else set()
            fresh, self._popups = now - self._popups, now
            if any(background.closes_without_focus(h) for h in fresh) or self._editor_opened(pid):
                self._timer = threading.Timer(30, self._late, (self._pool,))
                self._timer.daemon = True
                self._timer.start()
                threading.Thread(target=self._until_person, args=(self._timer, self._pool), daemon=True).start()
                return
        self._owed = None
        self.unseen.borrowed = False
        now = winapi.top_level(winapi.foreground())
        if now != fg and winapi.window_pid(now) != pid and now not in self.unseen:
            return  # the person has already gone on elsewhere
        winapi.move(*cursor)
        if fg and winapi.user32.IsIconic(fg):  # the person has minimized it meanwhile
            fg = self.unseen.next_window()
        if fg and fg != now and winapi.user32.IsWindow(fg):
            winapi.focus_window(fg)

    def _late(self, pool) -> None:
        with contextlib.suppress(RuntimeError):  # a new worker has taken over
            pool.submit(self._give_back, True)

    def _until_person(self, timer: threading.Timer, pool) -> None:
        """Give the focus back at once when the person types or moves the mouse meanwhile."""
        used = winapi.person_input()
        while timer is self._timer and timer.is_alive():
            if winapi.person_input() != used:
                timer.cancel()
                self._late(pool)
                return
            time.sleep(0.05)

    def _editor_opened(self, pid: int) -> bool:
        """Does a text field have the focus that was not there at the last observation?"""
        rect = self.uia.focused_field(pid)
        if rect is None or self.last is None:
            return False
        return not any(it.kind == "ui" and it.role in ("Edit", "Document", "ComboBox")
                       and all(abs(a - b) <= 6 for a, b in zip(it.rect, rect)) for it in self.last.items)

    # ------------------------------------------------------------ observation

    def snapshot(self, window: str = "", scope: str = "window", use_ocr: bool = True) -> Snapshot:
        wins = winapi.list_windows()
        notes: list[str] = []
        target: winapi.WindowInfo | None = None
        behind = background.wanted()
        if behind and self._before is not None:
            # What the last action opened: go on in it if it belongs to the same program.
            pid = winapi.window_pid(self.work_hwnd) if self.work_hwnd else 0
            self._keep_clear()
            wins = winapi.list_windows()
            popups = winapi.popups(self.work_hwnd) if self.work_hwnd else []
            for w in wins:
                if w.hwnd not in self._before and w.title and w.exe.lower() not in self.blocked and w.hwnd not in popups:
                    if w.pid == pid:
                        self._set_work_window(w.hwnd)
                    elif w.hwnd != self.work_window():  # a dialog may be shown from another process
                        notes.append("A new window appeared: \"%s\" [%s]. Observe it by name if it is yours."
                                     % (w.title[:60], w.exe))
            self._before = None
        if window:
            target = self.find_window(window)
            if target.exe.lower() not in self.blocked:
                dialog = self._answering(target.hwnd)
                if dialog != target.hwnd:
                    named, target = target, winapi.window_info(dialog)
                    notes.append("\"%s\" waits for an answer to this dialog that it has opened, \"%s\"."
                                 % (named.title[:60], target.title[:60]))
                    if behind:
                        self._show_behind(named)
                        self._set_work_window(named.hwnd)
                if behind:
                    self._show_behind(target)
                    self._set_work_window(target.hwnd)
                else:
                    self._focus(target)
            target = winapi.window_info(target.hwnd)
        elif behind and self.work_window():
            notes.append("The person is using the computer, so you work in the background, unseen. This window need not "
                         "be the active one: clicks and typing reach it where it is.")
            target = winapi.window_info(self.work_window())
            self._show_behind(target)
            target = winapi.window_info(target.hwnd)
        else:
            moved = self.back_to_work_window()
            if moved:
                notes.append(moved.strip("() "))
            fg = winapi.foreground()
            for w in wins:
                if w.hwnd == fg:
                    target = w
                    break
            if target is None and fg:
                fg_root = winapi.top_level(fg)
                info = winapi.window_info(fg_root)
                if info.title or info.exe:
                    target = info
            if behind and target is not None and target.exe.lower() not in self.blocked:
                notes.append("%shis is the window the PERSON is using right now, not one of yours. Work in it only if the task is about "
                             "it, and name it then. Otherwise open what you need (open_app) or name that (observe window=...)."
                             % ("The window you worked in is closed. T" if self._lost else "T"))
        if behind and target is not None and winapi._class(target.hwnd) == "MozillaWindowClass":
            notes.append("Firefox does not tell its controls while other windows cover it, and hardly works in the background. "
                         "Use Edge or Chrome instead (open_app) unless the task needs Firefox.")
        if target is not None and winapi.is_admins(target.hwnd):
            notes.append(ADMINS % target.title[:60])
        vx, vy, vw, vh = winapi.virtual_screen()
        screen = (vx, vy, vx + vw, vy + vh)
        if target is not None and not target.minimized and scope != "screen":
            l, t, r, b = target.rect
            region = (max(l, screen[0]), max(t, screen[1]), min(r, screen[2]), min(b, screen[3]))
            if region[2] - region[0] < 10 or region[3] - region[1] < 10:
                region = screen
            elif behind:
                region = with_popups(target.hwnd, region, screen)
        else:
            region = screen
        ui: list[Item] = []
        rows = []
        if target is not None and not target.minimized:
            try:
                if winapi.app_frozen(target.pid):
                    notes.append("This app is NOT RESPONDING (frozen), so only OCR text is listed. Give it a few "
                                 "seconds; if it stays frozen, tell the person.")
                elif target.pid in self._unreadable:
                    notes.append("This app's controls can't be read, so only OCR text is listed. Use look to see the rest.")
                else:
                    self._reading = target.pid
                    page = winapi.shows_page(target.hwnd)
                    if behind and page:
                        time.sleep(0.12)  # a page reports what has changed a moment later
                    loops = target.exe.lower() in LOOPING_APPS or winapi._class(target.hwnd).startswith("WindowsForms10.") \
                        and any(winapi._class(h) == "ComboLBox" for h in winapi.popups(target.hwnd))
                    ui = background.tick_boxes(target.hwnd, self.uia.elements(target.hwnd, region, careful=loops))
                    if page:
                        ui = self._with_page(target.hwnd, region, ui)
                    layers, seen = self._layers(target.hwnd, region), {(i.role, i.name, i.rect) for i in ui}
                    for layer in layers:  # menus that are not part of their window's tree
                        ui += [i for i in layer.items if (i.role, i.name, i.rect) not in seen]
                    ui, hidden = in_layers(ui, layers)
                    buttons = [i for i in ui if i.role in ("Button", "SplitButton")]
                    for i in ui:
                        i.rect = clear_part(i, buttons)
                    for h, n in hidden.items():
                        if winapi._title(h):  # not a menu or a list, which goes away by itself
                            notes.append("\"%s\" lies over this window and hides %d of its controls. Close it if you need them."
                                         % (winapi._title(h)[:60], n))
                    if use_ocr:
                        rows = self.uia.rows(ui, page)
                    self._reading = 0
            except Exception as ex:  # noqa: BLE001
                self._reading = 0
                notes.append("UI Automation failed for this window (%s); only OCR text is listed." % type(ex).__name__)
        listed = menus.boxes(target.hwnd) if target is not None else []
        if listed:  # a classic menu, listed as if it were open
            free = lambda i: not any(l <= i.center[0] < r and t <= i.center[1] < b for l, t, r, b in listed)
            for i in ui:
                if i.role == "MenuItem" and i.rect == menus.opened_from(target.hwnd):
                    i.flags = ["expanded" if f == "collapsed" else f for f in i.flags]
            ui = [i for i in ui if free(i)] + [Item(0, "ui", "MenuItem", e.name, e.rect, flags=e.flags)
                                               for e in menus.entries(target.hwnd)]
        text: list[Item] = []
        if use_ocr:
            try:
                cover_hwnd = target.hwnd if target is not None and region != screen else 0
                picture = grab(region, cover_hwnd, own_only=behind)
                if picture is not None:
                    text = self.ocr.read(picture, region[:2])
                else:
                    notes.append("Only the controls are listed: the text in this window cannot be read while other "
                                 "windows cover it.")
            except Exception as ex:  # noqa: BLE001
                notes.append("OCR failed (%s)." % ex)
        exact = None
        if ui:
            with contextlib.suppress(Exception):
                exact = self.uia.terminal(target.hwnd)
        if exact:
            (l, t, r, b), lines = exact
            text = lines + [i for i in text if not (l <= i.center[0] < r and t <= i.center[1] < b)]
        lines = []
        if rows and text:
            with contextlib.suppress(Exception):
                lines, text = put_rows(rows, text, target.hwnd, listed + [winapi.window_rect(h) for h in winapi.popups(target.hwnd)])
        if listed:
            text = [i for i in text if free(i)]
        items = reading_order(merge(ui, text) + lines)
        for i, it in enumerate(items, 1):
            it.id = i
        if target is not None and target.exe.lower() in self.blocked:
            notes.append("This is the chat app you are running in. You may read it, but clicks and typing here are refused. "
                         "Open or focus another window first (observe with window=..., or open_app).")
        snap = Snapshot(time.time(), None if scope == "screen" else target, region, items, wins, notes)
        self.last = snap
        if self._tried is not None and self._tried[1] is not None and self._state() != self._tried[2]:
            self._tried = None  # the last action did change something
        self.remember_work_window()
        return snap

    def _with_page(self, hwnd: int, region, ui: list[Item]) -> list[Item]:
        """A browser window that was covered or has just opened lists its page only after a
        moment."""
        # Later on it is missing only while a message of the page has to be answered.
        end = time.time() + (0 if hwnd in self._no_page else 1.5 if hwnd in self._had_page else 4)
        while not any(it.role == "Document" for it in ui):
            if time.time() > end:
                self._no_page.add(hwnd)
                break
            time.sleep(0.2)
            ui = self.uia.elements(hwnd, region)
        else:
            self._no_page.discard(hwnd)
            self._had_page.add(hwnd)
        return ui

    def observe_text(self, window: str = "", scope: str = "window", max_items: int = 150, wait: float = 0.0) -> str:
        if wait > 0:
            self._settle(min(wait, 30))
        self.shown = self.snapshot(window, scope)
        return describe(self.shown, max_items, self.blocked)

    def after_seeing(self, seen: Snapshot | None, action):
        """Do an action whose item numbers come from this observation. (Calls can overlap. Then
        the model has not seen yet what the one before changed.)"""
        self._seen = seen
        try:
            return action()
        finally:
            self._seen = None

    # ------------------------------------------------------------ targets

    def resolve(self, target: str, x: int | None, y: int | None) -> tuple[int, int, str]:
        """Turn '[12]', a piece of visible text, or x/y into a screen point."""
        if target:
            t = target.strip()
            self._hit = None
            m = re.fullmatch(r"[\[#]?\s*(\d+)\s*\]?", t)
            if m:
                seen = self._seen or self.shown
                if seen is None:
                    raise ActionError("Call observe first; there is no numbered list yet.")
                n = int(m.group(1))
                it = next((it for it in seen.items if it.id == n), None)
                if it is None:
                    raise ActionError("There is no item [%d] in the last observation. Call observe again." % n)
                self._hit = it = self._where_now(it, seen)
                return *it.center, "[%d] %s \"%s\"" % (n, it.role if it.kind == "ui" else "text", it.name)
            return self._find_text(t)
        self._hit = None
        if x is None or y is None:
            raise ActionError("Give a target (an item number like [12] or visible text) or both x and y.")
        return int(x), int(y), "point (%d,%d)" % (x, y)

    def _where_now(self, it: Item, seen: Snapshot) -> Item:
        """A numbered item, at the place where it is now: since the model saw the list, earlier
        steps may have scrolled the page, moved the item or had the page drawn anew."""
        if it.kind != "ui":
            return it
        gone = ActionError("[%d] %s \"%s\" is no longer there. Observe again before you go on." % (it.id, it.role, it.name))
        if it.el is None:  # an entry of a menu that is only listed as open
            for e in menus.entries(seen.window.hwnd if seen.window is not None else 0):
                if e.name == it.name:
                    return dataclasses.replace(it, rect=e.rect)
            raise gone
        l, t, r, b = seen.region
        if seen.window is not None:
            if winapi.user32.IsIconic(seen.window.hwnd) and background.wanted():
                self._show_behind(winapi.window_info(seen.window.hwnd))
            x, y = winapi.window_rect(seen.window.hwnd)[:2]  # the window itself may have been moved
            dx, dy = x - seen.window.rect[0], y - seen.window.rect[1]
            l, t, r, b = l + dx, t + dy, r + dx, b + dy

        def place() -> tuple[int, int, int, int] | None:
            try:
                shown = it.el if it.label is None else it.label
                if shown.CurrentIsOffscreen:
                    return 0, 0, 0, 0
                now = shown.CurrentBoundingRectangle
            except Exception:  # noqa: BLE001 - the control does not exist any more
                return None
            right = now.left - it.box + it.rect[2] - it.rect[0] if it.box else now.right
            rect = (max(now.left - it.box, l), max(now.top, t), min(right, r), min(now.bottom, b))
            if background.is_wpf(it.hwnd) or background.web_view(it.hwnd, *it.center):
                with contextlib.suppress(Exception):
                    rect = self.uia.in_sight(shown, rect)
            if rect[2] - rect[0] < 2 or rect[3] - rect[1] < 2:
                return 0, 0, 0, 0
            rect = clear_part(dataclasses.replace(it, rect=rect), seen.items)
            top = seen.window.hwnd if seen.window is not None else 0
            for h in winapi.popups(top) if it.hwnd == top else ():
                if self._popup_at(top, (rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2) == h:
                    rect = beside(rect, solid_part(h)) or rect
            return rect

        rect = place()
        if rect == (0, 0, 0, 0) and background.into_view(self.uia, it):  # it was scrolled away
            rect = place()
        if rect == (0, 0, 0, 0):
            raise gone
        if rect is None:
            same = [i for i in self.snapshot().items if i.kind == "ui" and (i.role, i.name) == (it.role, it.name)]
            if len(same) != 1:  # none, or there is no telling which
                raise gone
            return same[0]
        return it if rect == it.rect else dataclasses.replace(it, rect=rect)

    def _find_text(self, query: str) -> tuple[int, int, str]:
        q = _norm(query)
        if not q:
            raise ActionError("Empty text target.")
        for wait in (0, 0.7, 1.6):  # the page may still be loading, or the list being drawn anew
            if wait:
                self._settle(wait)
            found = self._look_for(self.snapshot(), query, q)
            if found:
                return found
        raise ActionError(
            "No text \"%s\" is visible in the active window. Call observe to see what is there, "
            "or use an item number or x/y." % query
        )

    def _look_for(self, snap: Snapshot, query: str, q: str) -> tuple[int, int, str] | None:
        best: list[tuple[int, Item, tuple[int, int]]] = []
        for it in snap.items:
            n = _norm(it.name)
            if not n and not it.value:
                continue
            score = 0
            point = it.center
            if n == q:
                score = 100
            elif it.kind == "ui" and n.startswith(q):
                score = 80
                if _norm(it.value) == q:
                    score = 90
            elif q in n:
                score = 70
                if it.kind == "text":
                    point = _sub_point(it, q) or point
            elif it.kind == "ui" and it.role != "Document" and _norm(it.value) == q:
                score = 90  # a cell of a table: its name only says where it is
            if score:
                if it.kind == "ui":
                    score += 4 if it.box else 5  # the text itself, not the tick box in front of it
                best.append((score, it, point))
        if not best:
            # tolerate small OCR mistakes: letters that look alike first
            q2 = reading.alike(query)
            for it in snap.items:
                n = reading.alike(it.name)
                if q2 and (n == q2 or len(q2) > 1 and q2 in n):
                    best.append((65 if n == q2 else 62, it, it.center))
        if not best:
            for it in snap.items:
                n = _norm(it.name)
                if not n:
                    continue
                r = max(difflib.SequenceMatcher(None, a, b).ratio()
                        for a, b in ((q, n), (q2, reading.alike(reading.without_signs(it.name)))) if a and b or a == q)
                if r >= 0.75:
                    best.append((int(r * 60), it, it.center))
        if not best:
            return None
        best.sort(key=lambda b: (-b[0], b[1].rect[1], b[1].rect[0]))
        score, it, (px, py) = best[0]
        self._hit = it
        desc = "%s \"%s\"" % (it.role if it.kind == "ui" else "text", it.name)
        if len(best) > 1 and best[1][0] == score:
            desc += " (first of %d matches)" % sum(1 for b in best if b[0] == score)
        return px, py, desc

    # ------------------------------------------------------------ safety checks

    def _out_of_reach(self, x: int, y: int) -> bool:
        """Does something that stays above all windows, such as a notification, cover this point of
        the window that was observed? The real mouse would hit that instead."""
        w = self.last.window if self.last is not None else None
        if w is None or not (w.rect[0] <= x < w.rect[2] and w.rect[1] <= y < w.rect[3]):
            return False
        return bool(winapi.covering(w.hwnd, x, y))

    def _check_point(self, x: int, y: int) -> None:
        vx, vy, vw, vh = winapi.virtual_screen()
        if not (vx <= x < vx + vw and vy <= y < vy + vh):
            raise ActionError("(%d,%d) is outside the screen (%d,%d)-(%d,%d)." % (x, y, vx, vy, vx + vw, vy + vh))
        hwnd = winapi.window_at(x, y)
        if hwnd:
            if winapi.window_info(hwnd).title == winapi.APPROVAL_TITLE:
                raise ActionError("That is the sign-in approval box. Only the person at the computer may answer it.")
            exe = winapi.process_name(winapi.window_pid(hwnd)).lower()
            if exe in self.blocked:
                raise ActionError(
                    "(%d,%d) is on the chat app window (%s). Clicking there is refused: you must not operate "
                    "your own chat or approve your own permission prompts. Focus another window first." % (x, y, exe)
                )
            self._check_rights(winapi.top_level(hwnd))
            if self._out_of_reach(x, y):
                raise ActionError(
                    "\"%s\" [%s] covers (%d,%d), so the real mouse can't reach it. If it is a notification, wait some seconds and "
                    "try again, or use the keyboard." % (winapi.window_info(hwnd).title[:60], exe, x, y))

    def _check_keyboard_target(self) -> None:
        fg = winapi.foreground()
        if fg:
            if winapi.window_info(fg).title == winapi.APPROVAL_TITLE:
                raise ActionError("The sign-in approval box is active. Only the person at the computer may answer it.")
            exe = winapi.process_name(winapi.window_pid(fg)).lower()
            if exe in self.blocked:
                raise ActionError(
                    "The active window is the chat app (%s); typing there is refused. "
                    "Click into or focus the window you want to type in first." % exe
                )
            self._check_rights(winapi.top_level(fg))

    def guard(self) -> None:
        t = threading.current_thread()
        if t.name.startswith("gcu-desktop") and t.ident != self._worker:
            raise ActionError("This action was given up on because it took too long.")
        reason = self.pause.check()
        if reason:
            raise ActionError(reason)

    # ------------------------------------------------------------ actions

    def click(self, target="", x=None, y=None, button="left", clicks=1) -> str:
        self.guard()
        moved = self.back_to_work_window()
        again = self._choose_again(target) if button == "left" and clicks == 1 else ""
        if again:
            return again
        px, py, desc = self.resolve(target, x, y)
        box = self._console_at(px, py)
        if box and button == "right":
            raise ActionError("A right click would paste the clipboard into this console. Use type_text and press_keys.")
        if box:
            if not background.wanted():
                self._focus(winapi.window_info(box))
            self._set_work_window(box)
            return "No click needed: type_text and press_keys reach this console without it."
        item, how = self._control_at(px, py), ""
        control = (item.role, item.name) if item is not None and button == "left" else ("", "")
        top = self.last.window.hwnd if self.last is not None and self.last.window is not None else 0
        listed = button == "left" and menus.holds(top, px, py)  # an entry of a menu that is only listed as open
        behind = background.wanted() or self._out_of_reach(px, py)
        if not listed and not (behind and menus.on_bar(top, px, py)):
            menus.close()
        if behind or listed:
            with clipboard.around_click(*control):
                if listed:
                    self._begin()
                    how = self._click_menu(top, px, py)
                else:
                    how = self._click_behind(px, py, button, clicks)
        if listed and not how:
            raise ActionError("This menu cannot be used that way. Observe again.")
        if behind and not how and button == "left" and top and top == self.work_window():
            # What is known about this place may be older than the last steps: no control was there, or it was disabled.
            self.snapshot(use_ocr=False)
            now = self._item_at(px, py)
            if now is not None and now.el is not None and "disabled" not in now.flags and (
                    item is None or item.el is None or "disabled" in item.flags or (now.role, now.name) != (item.role, item.name)):
                self._hit = self._tried = None
                with clipboard.around_click(now.role, now.name):
                    how = self._click_behind(px, py, button, clicks)
        if not how:
            if self._hit is not None and self._hit.hwnd == top != 0 and self._popup_at(top, px, py):
                raise ActionError("Something lies over %s now. Observe again before you go on." % desc)
            with self._borrowed():
                self._check_point(px, py)
                with clipboard.around_click(*control):
                    winapi.click(px, py, button, clicks)
                    time.sleep(0.05)
        else:
            self._give_back()
        self.remember_work_window()
        kind = {1: "Clicked", 2: "Double-clicked", 3: "Triple-clicked"}.get(clicks, "Clicked")
        if button != "left":
            kind = "%s-clicked" % button.capitalize()
        return moved + "%s %s at (%d,%d)%s." % (kind, desc, px, py, " " + how if how else "")

    def type_text(self, text: str, target="", press_enter=False, replace=False, method="type") -> str:
        self.guard()
        menus.close()
        if background.wanted() and self.work_window():
            menus.close_popup(self.work_window())  # letters would choose its entries
        if self._to_console([console.ESCAPE] * bool(replace) + console.text_keys(text + "\n" * bool(press_enter))):
            shown = text if len(text) <= 60 else text[:57] + "..."
            return "Typed %d characters (\"%s\")%s into the console." % (
                len(text), shown, " and pressed Enter" if press_enter else "")
        if not target:
            self._need_window()
        if target and re.fullmatch(r"\s*-?\d+(\.\d+)?\s*", text):
            done = self._set_slider(target, float(text))
            if done:
                return done
        if not background.wanted():
            at = self.resolve(target, None, None) if target else None
            replace = replace or at is not None and background.is_address(self.uia, winapi.window_at(*at[:2]), self._hit)
            if at and self._out_of_reach(*at[:2]) and self._focus_under(*at[:2]):
                target = ""  # it has the focus already
            return self._type(text, target, press_enter, replace, method, at)
        if target:
            px, py, _ = self.resolve(target, None, None)
            hit = self._control_at(px, py)
            hwnd = self.last.window.hwnd if self.last.window is not None else 0
            if hwnd:
                self._check_window(hwnd)
                if hit is not None and background.is_list(hit.el) and self._takes_clicks(hwnd, hit):
                    return self._choose(hwnd, hit, text)
                if background.is_address(self.uia, hwnd, hit) and self._beside_browser(hwnd):
                    self._choose_bar("address")
                    return self._type_in_bar(hwnd, text, press_enter, replace)
                self._field, self._page_focus = hit if background.is_field(self.uia, hit) and not self._within(hit) else None, False
                self._keys_to = self._keys_of(hwnd, hit, px, py)
                if self._field is None and (background.web_view(hwnd, px, py) or winapi._class(hwnd) == background.TK
                                            or background.is_wpf(hwnd) and background.takes_messages(hwnd, px, py)):
                    self._show_behind(winapi.window_info(hwnd))
                    self._begin()
                    self._post_click(hwnd, px, py)
                    time.sleep(0.15)
        top, field = self.work_window(), self._field
        if isinstance(self._in_bars, str) and not target:
            return self._type_in_bar(top, text, press_enter, replace)
        replace = replace or background.is_address(self.uia, top, field)
        if field is not None and self._page_focus and not target:  # the page may have moved the focus on
            now = background.focused(self.uia, top)
            if background.is_text(now) and not background.is_same(self.uia, now, field.el):
                self._field = field = None
        parts = background.date_parts(self.uia, field.el) if field is not None else []
        if parts:
            if self._takes_clicks(top, field):
                done = self._set_date(top, field, parts, text, press_enter)
            else:
                self._field = None
                with self._borrowed():
                    done = self._set_date(0, field, parts, text, press_enter)
            if done:
                return done
        apart = bool(top) and not self._one_for_all(top)  # each field takes its own keys
        if apart and ("\n" in text and field is not None or field is None and target):
            if not self._enter(top, *(field.center if field is not None else (px, py))):
                self._field = None if target else field
                with self._borrowed():
                    return self._type(text, target, press_enter, replace, method)
        if field is not None and background.is_password(field):
            raise ActionError("That is a password field. Do not type passwords: ask the person to type it themselves.")
        if field is not None and winapi._class(top).startswith((background.WINFORMS, background.WPF)) and self._enter(top, *field.center):
            # Such a program may not notice a text that was only set.
            if background.is_wpf(top):
                self._field = None  # it has the focus now, and a second click would mark a word
            done = self._type_behind(text, press_enter, replace, field)
            if done:
                return done
        # An editor with formatting must be typed into. As long as it is empty, it may look like a plain field.
        # A field with suggestions shows them while one types.
        editor = field is not None and (background.is_editor(self.uia, field.el) or bool(self._key_window()) and (
            field.role == "ComboBox" or background.is_browser(top) and self._in_own_bar(top, field) or background.takes_lines(field.el) and not background.value_of(self.uia, field)))
        if field is not None and not editor and "\n" not in text and (apart or not press_enter or not self._key_window()):
            if self.work_window():
                self._show_behind(winapi.window_info(self.work_window()))
            self._begin()
            clicked = self._takes_clicks(top, field) and (self._page_focus or background.is_there(
                self.uia, self._page_of(field), field) is not False)
            if clicked and not self._page_focus:
                self._post_click(top, *field.center)
                time.sleep(0.1)
            background.into_store_app(field)
            if background.is_site(self._keys_to):
                self._enter(top, *field.center)  # before it is filled: the address bar of File Explorer then shows its path
            now = background.fill(self.uia, field, text, replace)
            if clicked:
                background.stir(background.web_view(top, *field.center))
            if now is not None and background.is_editor(self.uia, field.el):
                replace, now = True, None  # it was one after all: the page has not heard of this text
            if now is not None:
                if press_enter and not self._press_behind(["enter"], 1):
                    with self._borrowed():
                        self._check_keyboard_target()
                        winapi.press_combo("enter")
                return "Filled %s \"%s\" in the background%s. It now holds \"%s\"." % (
                    field.role, field.name, " and pressed Enter" if press_enter else "", _excerpt(now, text))
        done = self._type_behind(text, press_enter, replace, self._whole_box() if target and field is None else None)
        if done:
            return done
        if target:
            self._field = None  # the target is clicked below
        with self._borrowed():
            return self._type(text, target, press_enter, replace, method)

    def _set_date(self, top: int, field: Item, parts: list, text: str, press_enter: bool) -> str:
        """Fill in a field of a web page for a date or a time, part by part: with posted clicks and keys
        in the window top, or with the real ones. "" if the text is no date and no time."""
        kinds = "".join(k for k, _ in parts)
        want = background.date_values(text, kinds)
        if not want:
            return ""
        if "p" in kinds and "h" in want:  # 2 PM
            want["p"], want["h"] = want["h"] // 12, (want["h"] + 11) % 12 + 1
        if top:
            self._show_behind(winapi.window_info(top))
            self._begin()
        page = background.web_view(top, *field.center) if top else 0
        write = (lambda s: background.post_text(page, s)) if top else winapi.type_unicode
        right = (lambda: background.post_combo(page, [0x27])) if top else (lambda: winapi.press_combo("right"))
        read = lambda el: background.value_of(self.uia, Item(0, "ui", "Spinner", "", field.rect, el=el)) or ""
        right_now = lambda kind, v: kind not in want or kind == "p" or (int(v) == want[kind] if v.isdigit() else kind == "M" and v != "")
        opened = lambda: set(winapi.popups(top or winapi.top_level(winapi.foreground())))
        for _ in range(2):
            r, there = parts[0][1].CurrentBoundingRectangle, opened()
            x, y = (r.left + r.right) // 2, (r.top + r.bottom) // 2
            if top:
                self._post_click(top, x, y)
            else:
                self._check_point(x, y)
                winapi.click(x, y)
            time.sleep(0.15)
            if opened() - there:  # the page opens the calendar itself; then the keys go there
                background.post_combo(page, [0x1B]) if top else winapi.press_combo("escape")
                time.sleep(0.15)
            for kind, el in parts:
                if kind not in want:
                    right()
                elif kind == "Y":  # it could have two more digits
                    write("%04d" % want[kind])
                    right()
                else:  # after two digits the next part has the focus
                    write("AP"[want[kind]] if kind == "p" else "%02d" % want[kind])
                    if kind == "M" and "D" not in kinds:  # but not after the name of a month
                        end = time.time() + 0.5
                        while not right_now(kind, read(el)) and time.time() < end:
                            time.sleep(0.05)
                        if not read(el).isdigit():
                            right()
            time.sleep(0.2)
            now = [read(el) for _, el in parts]
            if all(right_now(k, v) for (k, _), v in zip(parts, now)):
                break
        if press_enter:
            background.post_combo(page, [0x0D]) if top else winapi.press_combo("enter")
        shown = {k: v for (k, _), v in zip(parts, now)}
        return "Filled %s \"%s\"%s%s. It now holds %s." % (
            field.role, field.name, " in the background" if top else "", " and pressed Enter" if press_enter else "",
            ", ".join("%s %s" % (dict(Y="year", M="month", D="day", W="week", h="hour", m="minute", s="second", p="half of the day")[k],
                                 shown[k]) for k in "YMWDhmsp" if k in shown))

    def _choose(self, top: int, item: Item, name: str) -> str:
        """Choose an entry of a drop-down list of a web page: open the list, type the name, press Enter."""
        for attempt in range(3):  # a click of the person in the same browser closes the list
            if attempt:
                time.sleep(1.1)  # until the list has forgotten the letters it has got
            self._show_behind(winapi.window_info(top))
            self._begin()
            self._post_click(top, *item.center)
            time.sleep(0.25)
            self._field, page = None, background.web_view(top, *item.center)
            background.post_text(page, name)
            time.sleep(0.15)
            background.post_combo(page, [0x0D])
            now = self._holds(item, name)
            if _norm(now or "") == _norm(name) or not background.beside_person(top):
                break
        return "Chose \"%s\" in the list \"%s\", in the background." % (now, item.name) if _norm(now or "") == _norm(name) else \
            "The list \"%s\" now stands at \"%s\". Click it to see its entries, if that is not the right one." % (item.name, now)

    def _set_slider(self, target: str, number: float) -> str:
        """A number for a slider: move it there. "" if the target is none, or does not allow it."""
        seen, m = self._seen or self.shown, re.fullmatch(r"[\[#]?\s*(\d+)\s*\]?", target.strip())
        it = next((i for i in seen.items if i.id == int(m.group(1))), None) if m and seen is not None else None
        if it is None or it.role != "Slider":
            return ""
        self.resolve(target, None, None)  # it must still be there
        if self._hit.hwnd and self.last is not None and self.last.window is not None:
            self._check_window(self.last.window.hwnd)
            if background.wanted():
                self._show_behind(winapi.window_info(self.last.window.hwnd))
        self._begin()
        now = background.set_number(self.uia, self._hit, number)
        return "" if now is None else "The slider \"%s\" now stands at %g." % (it.name, now)

    def _focus_under(self, x: int, y: int) -> bool:
        """Give the focus to what is at a point where something covers the window. Then the real
        keyboard reaches it."""
        top = self.last.window.hwnd
        self._check_window(top)
        if winapi.top_level(winapi.foreground()) != top:
            self._focus(winapi.window_info(top))
        if background.takes_messages(top, x, y):
            self._post_click(top, x, y)
        else:
            try:
                self._hit.el.SetFocus()
            except Exception:  # noqa: BLE001 - recognized text only, or it takes no focus
                return False
        time.sleep(0.25)
        return True

    def _type(self, text: str, target: str, press_enter: bool, replace: bool, method: str, at=None) -> str:
        """Type with the real keyboard, into the target if there is one (at: where that is, if known)."""
        msg = ""
        if not target:
            msg = self.back_to_work_window()
            self._for_real()
        if target:
            px, py, desc = at or self.resolve(target, None, None)
            self._check_point(px, py)
            winapi.click(px, py)
            time.sleep(0.25)
            msg = "Clicked %s at (%d,%d). " % (desc, px, py)
            if self._hit is not None and self._hit.el is not None and background.is_list(self._hit.el):
                press_enter = True  # typing only marks an entry of the open list
            parts = background.date_parts(self.uia, self._hit.el) if self._hit is not None and self._hit.el is not None else []
            done = self._set_date(0, self._hit, parts, text, press_enter) if parts else ""
            if done:
                return done
            field = self._hit if self._hit is not None and self._hit.role == "Edit" and self._hit.value else None
            if not replace and (self._whole_box() or background.is_field(self.uia, field)):
                self._check_keyboard_target()
                winapi.press_combo("ctrl+end" if self._whole_box() else "end")  # the click may be in the middle of its text
        self._check_keyboard_target()
        if self.uia.focused_is_password():
            raise ActionError(
                msg + "The focused field is a password field. Do not type passwords: ask the person to type it themselves."
            )
        fg = winapi.foreground()
        if replace:
            winapi.press_combo("ctrl+a")
            time.sleep(0.05)
            if not text:
                winapi.press_combo("delete")
        if method == "paste":
            winapi.paste_text(text)
        elif background.better_pasted(self.uia, fg, text, self._hit if target else None):
            body = text.rstrip("\r\n")
            winapi.paste_text(body)
            winapi.type_unicode(text[len(body):])
        else:
            # Type in small pieces and stop if another window takes the focus,
            # so the rest of the text never lands somewhere unintended.
            rest = self._start(fg, text, winapi.type_unicode, lambda: winapi.press_combo("ctrl+end"))
            done = len(text) - len(rest)
            for piece in re.findall(r"\n|[^\n]{1,12}", rest):
                if winapi.foreground() != fg:
                    winapi.release_modifiers()
                    title = winapi.window_info(winapi.foreground()).title if winapi.foreground() else ""
                    raise ActionError(
                        msg + "Stopped after %d of %d characters: the focus moved to another window (\"%s\"). "
                        "Check the screen before typing again." % (done, len(text), title)
                    )
                if piece == "\n" and background.is_wpf(fg):
                    background.at_rest(fg)
                winapi.type_unicode(piece)
                done += len(piece)
                time.sleep(0.02)
        if background.in_address(self.uia, winapi.top_level(fg)):
            winapi.press_combo("delete")  # it completes what is typed there with a page that was visited once
        if press_enter:
            self._in_bars = False
            time.sleep(0.05)
            if background.is_wpf(fg):
                background.at_rest(fg)
            winapi.press_combo("enter")
        winapi.release_modifiers()
        shown = text if len(text) <= 60 else text[:57] + "..."
        return msg + "Typed %d characters (\"%s\")%s." % (len(text), shown, " and pressed Enter" if press_enter else "")

    def press_keys(self, keys: str, times: int = 1) -> str:
        self.guard()
        combos = [c for c in re.split(r"[,\s]+", keys.strip()) if c]
        if not combos:
            raise ActionError("No keys given.")
        for c in combos:
            winapi.parse_combo(c)  # validate all first
        times = max(1, min(int(times), 50))
        if self._to_console([console.combo_key(winapi.parse_combo(c)) for c in combos] * times):
            return "Pressed %s%s in the console." % (" then ".join(combos), " x%d" % times if times > 1 else "")
        if not any(v in (0x5B, 0x5C) for c in combos for v in winapi.parse_combo(c)):  # the Windows key works everywhere
            self._need_window()
        moved = self.back_to_work_window()
        if background.wanted() or menus.is_open(self.work_window()):
            done = self._press_behind(combos, times)
            if done:
                self._give_back()
                return done
        terminal, notes = winapi._class(self.work_window()) == "CASCADIA_HOSTING_WINDOW_CLASS", []
        with self._borrowed():
            self._for_real()
            for _ in range(times):
                for c in combos:
                    self._check_keyboard_target()
                    with clipboard.around_keys(winapi.parse_combo(c), terminal) as said:
                        winapi.press_combo(c)
                        time.sleep(0.06)
                    notes += said
                    if winapi.parse_combo(c) in ([0x0D], [0x1B]):
                        self._in_bars = False
            winapi.release_modifiers()
        self.remember_work_window()
        return moved + "Pressed %s%s.%s" % (" then ".join(combos), " x%d" % times if times > 1 else "", "".join(notes))

    # ------------------------------------------------------------ several steps in one call

    MAX_STEPS = 25
    _VERBS = ("click", "double_click", "right_click", "hover", "type", "type_enter", "paste", "keys", "scroll", "wait")

    def _parse_step(self, raw: str) -> tuple[str, str]:
        m = re.match(r"\s*([A-Za-z_]+)\s*(.*)$", raw or "", re.S)
        verb = m.group(1).lower() if m else ""
        if verb not in self._VERBS:
            raise ActionError("Step %r: start it with one of %s." % (raw, ", ".join(self._VERBS)))
        arg = m.group(2)
        if verb not in ("type", "type_enter", "paste"):
            arg = arg.strip()
        if verb != "wait" and verb != "scroll" and not arg:
            raise ActionError("Step %r needs something after %s." % (raw, verb))
        return verb, arg

    def _point_args(self, arg: str):
        m = re.fullmatch(r"\(?\s*(-?\d+)\s*[,，]\s*(-?\d+)\s*\)?", arg)
        return ("", int(m.group(1)), int(m.group(2))) if m else (arg, None, None)

    def _run_step(self, verb: str, arg: str) -> str:
        if verb in ("click", "double_click", "right_click"):
            target, x, y = self._point_args(arg)
            if verb == "right_click":
                return self.click(target, x, y, "right", 1)
            return self.click(target, x, y, "left", 2 if verb == "double_click" else 1)
        if verb == "hover":
            return self.hover(*self._point_args(arg))
        if verb in ("type", "type_enter", "paste"):
            return self.type_text(arg.replace("\\n", "\n"), "", verb == "type_enter", False,
                                  "paste" if verb == "paste" else "type")
        if verb == "keys":
            return self.press_keys(arg, 1)
        if verb == "scroll":
            parts = arg.split()
            direction = parts[0].lower() if parts else "down"
            amount = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 5
            return self.scroll(direction, amount)
        secs = float(arg) if arg else 1.0
        self._settle(max(0.0, min(secs, 10.0)))
        return "Waited %.1f s." % secs

    @staticmethod
    def _settle_time(verb: str, arg: str) -> float:
        """How long to watch for a new window after a step."""
        if verb == "keys":
            keys = re.split(r"[\s,]+", arg.lower())
            if any("+" in k or k in ("enter", "return", "alt", "apps", "menu") or re.fullmatch(r"f\d{1,2}", k)
                   for k in keys):
                return 1.5
            return 0.4
        if verb == "type_enter":
            return 1.5
        if verb in ("click", "double_click", "right_click", "hover"):
            return 0.6
        if verb == "wait":
            return 0.1
        return 0.3

    @staticmethod
    def _keyboard_next(rest) -> bool:
        """Does the next of these steps (after waiting) need the real keyboard or mouse?"""
        verb = next((v for v, _ in rest if v != "wait"), "")
        return verb in ("keys", "type", "type_enter", "paste", "double_click", "right_click")

    def do_steps(self, steps: list[str], stop_on_change: bool = True) -> str:
        """Run several actions back to back without a round trip to the model between them.
        Between steps it only checks cheaply that no new window or dialog appeared and the
        active window is still the same; if one did, it stops so the model can look first."""
        self.guard()
        steps = [s for s in (steps or []) if s and s.strip()]
        if not steps:
            raise ActionError("No steps given.")
        if len(steps) > self.MAX_STEPS:
            raise ActionError("At most %d steps per call." % self.MAX_STEPS)
        parsed = [self._parse_step(s) for s in steps]  # check them all before doing anything
        try:
            return self._do_steps(parsed, steps, stop_on_change)
        finally:
            self._keep = False
            self._give_back()

    def _do_steps(self, parsed, steps: list[str], stop_on_change: bool) -> str:
        lines: list[str] = []
        baseline = 0
        for i, ((verb, arg), raw) in enumerate(zip(parsed, steps), 1):
            before = {w.hwnd for w in winapi.list_windows()}
            # A borrowed keyboard is kept for the next step, unless that has to wait for long.
            self._keep = self._keyboard_next(parsed[i:]) and self._settle_time(verb, arg) < 1
            try:
                self.guard()
                msg = self._run_step(verb, arg)
            except ActionError as ex:
                lines.append("%d. %s -> NOT DONE: %s" % (i, raw.strip(), ex))
                if i < len(parsed):
                    lines.append("Stopped here; steps %d-%d were not run." % (i + 1, len(parsed)))
                break
            lines.append("%d. %s -> %s" % (i, raw.strip(), msg.strip()))
            if i == len(parsed):
                break
            if not stop_on_change:
                self._settle(0.3)
                continue
            # Watch for a while for a window or dialog the step may open. Dialogs can take
            # over a second to appear (e.g. Save As after ctrl+shift+s), so steps that tend
            # to open one are watched longer; plain typing and clicks only briefly.
            reason, fg, used = "", 0, winapi.person_input()
            deadline = time.time() + self._settle_time(verb, arg)
            while True:
                self._settle(0.1)
                if self._owed is not None and winapi.person_input() != used:
                    self._give_back(True)  # the person goes on typing: at once
                fg = winapi.top_level(winapi.foreground())
                fresh = [w for w in winapi.list_windows()
                         if w.hwnd not in before and w.title and w.exe.lower() not in self.blocked]
                if fresh:
                    reason = "a new window appeared: \"%s\" [%s]" % (fresh[0].title[:60], fresh[0].exe)
                elif baseline and fg and fg != baseline and not self._is_blocked(fg) and not background.wanted():
                    reason = "the active window changed to \"%s\"" % winapi.window_info(fg).title[:60]
                if reason or time.time() >= deadline:
                    break
            if not baseline:
                baseline = fg
            if reason:
                lines.append("Stopped after step %d because %s; steps %d-%d were not run. "
                             "Check the screen below, then continue." % (i, reason, i + 1, len(parsed)))
                break
        done = sum(1 for ln in lines if re.match(r"\d+\. ", ln) and "NOT DONE" not in ln)
        return "Did %d of %d steps:\n%s" % (done, len(parsed), "\n".join(lines))

    def scroll(self, direction="down", amount=5, target="", x=None, y=None) -> str:
        self.guard()
        if direction not in ("up", "down", "left", "right"):
            raise ActionError("direction must be up, down, left or right.")
        menus.close()
        self.back_to_work_window()
        behind = background.wanted()
        if target or (x is not None and y is not None):
            px, py, desc = self.resolve(target, x, y)
        else:
            w = (self.work_window() if behind else 0) or winapi.foreground()
            l, t, r, b = winapi.window_rect(w) if w else (0, 0, *winapi.primary_size())
            px, py, desc = (l + r) // 2, (t + b) // 2, "the middle of the active window"
        w = self.work_window() if behind or self._out_of_reach(px, py) else 0
        how = self._scroll_behind(w, px, py, direction, amount) if w else ""
        if how == "end":
            return "Nothing to scroll: this is already the %s end." % {"down": "lower", "up": "upper"}.get(direction, direction)
        if not how:
            with self._borrowed():
                self._check_point(px, py)
                winapi.scroll(px, py, direction, amount)
        return "Scrolled %s by %d at %s (%d,%d)." % (direction, amount, desc, px, py)

    def _scroll_behind(self, w: int, x: int, y: int, direction: str, amount: int) -> str:
        """Scroll in the background: "moved", "end", or "" if it takes the real wheel."""
        self._check_window(w)
        self._show_behind(winapi.window_info(w))
        self._begin()
        browser = bool(background.web_view(w, x, y))
        with self.unseen.solid():
            # Browsers take a wheel message only for a point where Windows finds their window.
            wheel = background.takes_messages(w, x, y) and (not browser or winapi.window_at(x, y) == w)
            how = background.scroll(self.uia, w, x, y, direction, amount) if wheel and background.is_wpf(w) else ""
            if wheel and not how:
                background.post_scroll(w, x, y, direction, amount)
                background._handled(w)
                time.sleep(0.05)
                how = "moved"
        if how or winapi.process_name(winapi.window_pid(w)).lower() in LOOPING_APPS:
            return how
        return background.scroll(self.uia, w, x, y, direction, amount)

    def drag(self, from_target="", to_target="", x1=None, y1=None, x2=None, y2=None) -> str:
        self.guard()
        menus.close()
        self.back_to_work_window()
        ax, ay, adesc = self.resolve(from_target, x1, y1)
        a = self._control_at(ax, ay)
        bx, by, bdesc = self.resolve(to_target, x2, y2)
        b = self._control_at(bx, by)
        behind = background.wanted() or self._out_of_reach(ax, ay) or self._out_of_reach(bx, by)
        how = self._drag_behind(a, (ax, ay), b, (bx, by)) if behind else ""
        if not how:
            with self._borrowed(brief=True):
                self._check_point(ax, ay)
                self._check_point(bx, by)
                winapi.drag(ax, ay, bx, by)
        at = lambda desc, x, y: desc if desc.startswith("point") else "%s (%d,%d)" % (desc, x, y)
        return "Dragged from %s to %s%s." % (at(adesc, ax, ay), at(bdesc, bx, by), " in the background" + how if how else "")

    def _drag_behind(self, a: Item | None, at: tuple[int, int], b: Item | None, to: tuple[int, int]) -> str:
        """Drag in the background. Returns how it was done, or "" if it takes the real mouse."""
        top = self.last.window.hwnd if self.last is not None and self.last.window is not None else 0
        if not top:
            return ""
        self._check_window(top)
        if winapi._class(top) == background.EXPLORER:
            return self._drop_behind(top, a, at, b, to)
        part = self._popup_at(top, *at) or top
        if not _holds(part, *at) or not _holds(part, *to) or part != top and not background.is_popup(part) \
                or not background.takes_drags(part, *at):
            return ""
        self._show_behind(winapi.window_info(top))
        if self._in_vain(("drag", top, at, to)):
            return ""
        self._polite(top, 1)
        self._begin()
        self._field = None
        with self.unseen.within_reach(part, *at) if part != top else self._findable(top, *at):
            if not background.post_drag(part, *at, *to):
                return ""
        self._page_focus = True
        return "; if nothing changed, repeat it once and the real mouse is used"

    def _drop_behind(self, top: int, a: Item | None, at: tuple[int, int], b: Item | None, to: tuple[int, int]) -> str:
        """Files dragged onto a folder in the same folder window: that needs no mouse. Returns
        what was done, or "" if it is something else."""
        file, folder = background.list_entry(self.uia, a, *at), background.list_entry(self.uia, b, *to)
        if file is None or folder is None:
            return ""
        self._begin()
        # If the file is one of several that are selected, they all go along.
        if not background.select(self.uia, file):
            return ""
        name = folder.CurrentName
        try:
            how = files.drop(top, file.CurrentName, name)
            return how and ": " + how
        except FileExistsError as ex:
            raise ActionError('Nothing was moved: "%s" already has %s. To replace it, use ctrl+x and ctrl+v in that folder; '
                              "File Explorer then asks what to do." % (name, ", ".join('"%s"' % n for n in ex.args))) from None

    def open_app(self, name: str) -> str:
        self.guard()
        behind = background.wanted()
        if behind:
            return self._open_behind(name)
        before = {w.hwnd for w in winapi.list_windows()}
        fg_before = winapi.foreground()
        what = apps.launch(name)
        deadline = time.time() + 12
        new = None
        while time.time() < deadline:
            time.sleep(0.4)
            wins = winapi.list_windows()
            fresh = [w for w in wins if w.hwnd not in before]
            if fresh:
                new = fresh[0]
                break
            fg = winapi.foreground()
            if fg and fg != fg_before:
                new = winapi.window_info(winapi.top_level(fg))
                break
        if new is None:
            return "%s, but no new window appeared within 12 seconds (it may already have been open, or still be loading)." % what.capitalize()
        time.sleep(0.8)
        if not winapi.user32.IsWindow(new.hwnd):  # it was only a start-up picture
            new = next((w for w in winapi.list_windows() if w.hwnd not in before), new)
        try:
            winapi.focus_window(new.hwnd)
        except Exception:
            pass
        self.remember_work_window()
        return "%s; window \"%s\" is now open." % (what.capitalize(), new.title)

    def _open_behind(self, name: str) -> str:
        """Start a program without the person noticing: its windows work unseen from the start."""
        self._begin()
        found: list[int] = []
        ready, stop = threading.Event(), threading.Event()
        threading.Thread(target=self._receive, args=(name, self._before, self._person, found, ready, stop),
                         name="gcu-open", daemon=True).start()
        try:
            what = apps.launch(name, quiet=True)
        except BaseException:
            stop.set()  # there is no such program: nothing will come
            raise
        if not ready.wait(15) or not found:
            return "%s, but no new window appeared within 15 seconds (it may already have been open, or still be loading)." % what.capitalize()
        pid = winapi.window_pid(found[-1])
        self._programs.setdefault(pid, {h for h in self._before or () if winapi.window_pid(h) == pid})
        self._set_work_window(found[-1])
        return "%s; window \"%s\" is now open, in the background." % (
            what.capitalize(), winapi.window_info(self.work_window() or found[-1]).title)

    def _receive(self, name: str, before: set[int], person, found: list[int], ready: threading.Event,
                 stop: threading.Event) -> None:
        """Hide the windows of a program that is starting, for as long as start-up pictures and
        slow programs may take, and keep the person's window the active one."""
        front, used = person
        began, end, settled = time.time(), time.time() + 60, 0.0
        came: list[int] = []  # windows that were open before and came to the front
        file = os.path.splitext(os.path.basename(name.rstrip("\\/")))[0].lower()
        browser = os.path.basename(apps._default_browser()).lower() if name.lower().startswith("http") else ""
        titles = {w.hwnd: w.title for w in winapi.list_windows()}
        out_of_sight = {h for h in titles if winapi.user32.IsIconic(h) or winapi.fully_covered(h)}

        def ours(w: winapi.WindowInfo) -> bool:
            """Was this window opened by the start, not by the person at the same time?"""
            exe = os.path.splitext(w.exe.lower())[0]
            return winapi.process_started(w.pid) >= began - 0.1 or winapi.person_input() == used or w.exe.lower() == browser \
                or bool(file) and (file in w.title.lower() or file in exe) or os.path.isdir(name) and exe == "explorer"

        def keep_front(tries: int) -> int:
            nonlocal front
            fg = winapi.top_level(winapi.foreground())
            if winapi.user32.IsIconic(front):  # the person has minimized it: they go on with their next one
                gone, front = front, self.unseen.next_window()
                if fg == gone:
                    winapi.hand_back(front)
                    return 0
            if not fg or fg == front or self._held or not winapi.user32.IsWindow(front):
                return 0
            if fg in before:
                if fg not in self.unseen and winapi.person_input() != used:
                    return tries  # they went there themselves
                if fg not in came and fg not in self.unseen and not self._is_blocked(fg):
                    came.append(fg)
            elif not ours(winapi.window_info(fg)):
                return tries
            winapi.hand_back(front) if (tries + 1) % 20 else winapi.focus_window(front)
            return tries + 1

        def guard() -> None:
            """The person goes on where they were, whatever comes to the front."""
            tries = 0
            while time.time() < end and not stop.is_set():
                time.sleep(0.004)
                with contextlib.suppress(Exception):  # the window may be gone by now
                    tries = keep_front(tries)

        def look() -> None:
            nonlocal end, settled
            for w in winapi.list_windows():
                if w.hwnd in before and w.title != titles.get(w.hwnd) and file and file in w.title.lower():
                    came[:] = [w.hwnd] + [h for h in came if h != w.hwnd]  # it shows the file now, in a new tab
                if w.hwnd in before or w.hwnd in found or self._is_blocked(w.hwnd) or not ours(w):
                    continue
                self.unseen.hide(w.hwnd, veil=True)
                if not found:
                    settled = time.time() + 1.5  # it may be a start-up picture that makes way
                if not any(winapi.user32.IsWindow(h) for h in found):
                    found.append(w.hwnd)
            if ready.is_set():
                return
            waited = time.time() - began
            if not found and not came and waited > 5:  # is it open already, and stayed where it is?
                with contextlib.suppress(ActionError):
                    came.append(self.find_window(name if not os.path.exists(name) else file or name).hwnd)
            if not found and came and waited > 3 and not self._is_blocked(came[0]):  # it was open already
                found.append(came[0])
                if came[0] in out_of_sight:
                    self.unseen.hide(came[0])
            if found and time.time() > settled and winapi.user32.IsWindow(found[-1]):
                ready.set()
                winapi.lock_front(False, "open")
                end = time.time() + 15  # a real window after a start-up picture

        winapi.lock_front(True, "open")
        threading.Thread(target=guard, name="gcu-guard", daemon=True).start()
        try:
            while time.time() < end and not stop.is_set():
                self.unseen.acted()
                try:
                    look()
                except Exception as ex:  # noqa: BLE001 - a window that closed at this very moment
                    self.log("OPEN error: %r" % ex)
                time.sleep(0.02)
        finally:
            if not ready.is_set():
                winapi.lock_front(False, "open")

    def focus(self, window: str) -> str:
        self.guard()
        w = self.find_window(window)
        blocked = w.exe.lower() in self.blocked
        if background.wanted() and not blocked:
            self._show_behind(w)
            self._set_work_window(w.hwnd)
            return "Now working in \"%s\", in the background: the person is using the computer." % w.title
        self._focus(w)
        if not blocked:
            self._set_work_window(w.hwnd)
        return "Brought \"%s\" to the front." % w.title


def _holds(hwnd: int, x: int, y: int) -> bool:
    l, t, r, b = winapi.window_rect(hwnd)
    return l <= x < r and t <= y < b


def _excerpt(now: str, typed: str) -> str:
    """Of a long text in a field, the end of what was typed, or else the beginning."""
    if len(now) <= 80:
        return now
    tail = typed.rstrip("\n").rpartition("\n")[2][-40:]
    end = now.rfind(tail) + len(tail) if tail and tail in now else 77
    return ("..." if end > 77 else "") + now[max(0, end - 77):end] + ("..." if end < len(now) else "")


def _sub_point(it: Item, q: str) -> tuple[int, int] | None:
    """Centre of the words inside an OCR line that spell q."""
    chars: list[int] = []
    s = ""
    for wi, (text, _) in enumerate(it.words):
        for ch in _norm(text):
            s += ch
            chars.append(wi)
    k = s.find(q)
    if k < 0:
        return None
    ws = sorted(set(chars[k: k + len(q)]))
    rects = [it.words[i][1] for i in ws]
    l = min(r[0] for r in rects)
    t = min(r[1] for r in rects)
    r_ = max(r[2] for r in rects)
    b = max(r[3] for r in rects)
    return (l + r_) // 2, (t + b) // 2
