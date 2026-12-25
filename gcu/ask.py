"""gsa (Gemini SubAgent): ask the Gemini desktop app something from the command line and print its reply.

Lets another agent (or a script) hand work to Gemini: the question is pasted into
the Gemini window on this PC, the command waits until Gemini has finished answering,
then prints the reply as text. Gemini answers with its full abilities, including the
apps connected to it (Windows Computer Use, Google apps ...).

    gsa "question"                    ask in the chat that is open now
    gsa --new "question"              ask in a new chat
    gsa --new --file a.py "review"    add files (their text) to the question
    gsa --new --mode 氦 "question"    pick a model first (自动 / 氦 / Neon / Carbon)
                                      (2026-12-20: in a normal chat Neon and Carbon replaced
                                      answers about desktop-automation code with
                                      "我只是一个语言模型…"; 氦 and task mode worked)
    gsa --task Desktop "task"         任务 (task) mode: Gemini works as an agent and can
                                      read the connected folder itself (Desktop, Users ...)
    gsa --new --cleanup "question"    delete the chat once the reply is read (never a chat that
                                      was there before the question), and leave the window as it was
    gsa --chat ID "question"          go on in an earlier chat (its id is printed as [chat: ...])
    gsa --delete-chat ID              delete a chat, given by its id, address or title
    gsa --modes                       list the models in the mode menu
    type q.txt | gsa --new -          read the question from stdin

The reply is also saved under state/ask/.

A chat is known by the id in its address, never by "the chat that is open now": the person, or the
search for the chat that a screenshot belongs to (see vision.py), may open another one at any time.
Replies are read from the question's own chat only, and only that one is ever deleted.

It works in the background: controls are operated through UI Automation, without the mouse,
the keyboard or the clipboard, and the active window stays the active one. Gemini may be
minimized or covered. Its page would stand still then, so its window works unseen until gsa is
done (see unseen.py); afterwards it is minimized or covered again.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from _ctypes import COMError

from . import background, winapi
from .observe import UIA, Snap, raw
from .unseen import Unseen, start_by_explorer

BUSY_BUTTON = "停止回答"
INPUT_NAME = "为 Gemini 输入提示"
NEW_CHAT = "发起新对话"
MODE_BUTTON = "打开模式选择器"
REPLY_CLASS = "markdown-main-panel"
SAID_CLASS = "screen-reader-user-query-label"  # "你说 " and the first 100 characters of a message to Gemini
UIA_BUTTON, UIA_EDIT, UIA_LINK, UIA_TEXT, UIA_MENUITEM, UIA_RADIO = 50000, 50004, 50005, 50020, 50011, 50013
UIA_DOCUMENT = 50030
P_NAME, P_TYPE, P_RECT, P_CLASS, P_ENABLED, P_VALUE = 30005, 30003, 30001, 30012, 30010, 30045
INVOKE, VALUE, EXPAND, TEXT_PATTERN, TOGGLE, SCROLL_ITEM = 10000, 10002, 10005, 10014, 10015, 10017
SEND_BUTTON = "发送"
RATE_BUTTON = "答得好"  # thumbs up: Gemini adds it under a reply once the reply is complete
MODE_NAMES = (("氦", "Helium"), ("氖", "Neon"), ("碳", "Carbon"))  # Gemini shows either name
NO_STALL_SWITCH = "--disable-backgrounding-occluded-windows"
SNAP_PROPS = ("CachedName", "CachedControlType", "CachedClassName", "CachedBoundingRectangle", "CachedIsEnabled")
# Questions that Gemini lays over the whole page, and the button that just closes them.
OVERLAYS = (("你已经与 Gemini 聊了好一会儿", "知道了"),  # "休息一下" (take a break), after long use
            ("要取消生成回答吗", "不要"))  # it took a press of 发送 (send) for one of 停止 (stop)
# Gemini may ask for a permission in the middle of an answer. Only the question whether it may
# run code on its remote computer (in Google's cloud, with network access) can be allowed for
# the rest of a chat.
DENY, ALLOW_IN_CHAT = "不允许", "在此对话中允许"
CHAT_LIST = "近期对话"
CHAT_MENU = "“%s”的更多选项"  # the button in a chat's row, named after the chat
DELETE_QUESTION = "要删除对话吗？"
CHAT_URL = re.compile(r"gemini\.google\.com/(?:u/\d+/)?(?:app|gem/[^/?#]+)/([\w-]+)")
CODE_WORD = "截图码"  # Gemini ends its reply with such a code when it waits for a screenshot
LOOK_CODE = re.compile(CODE_WORD + r"\W{0,4}([A-Z2-9]{6})")
LOOK_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "state", "look.json")
LOOK_LIMIT = 450  # seconds after which a screenshot is not on its way any more
MAX_FILE_CHARS = 400_000
PERMISSION_WAIT = 120  # seconds for the person to answer a question of Gemini's
IN_USE = 120  # seconds without input after which the person has finished with Gemini's window


class AskError(Exception):
    pass


class ChatMoved(AskError):
    """Another chat was opened in Gemini's window before the question was sent."""


def look_state(code: str = "") -> tuple[str, float]:
    """The latest screenshot for a Gemini chat (or the one with this code): waiting, posted or
    failed, or "" if there is none; and for how many seconds. Written by vision.py."""
    try:
        with open(LOOK_FILE, encoding="utf-8") as f:
            d = json.load(f)
        age = time.time() - d["time"]
        if code in ("", d["code"]) and (d["state"] != "waiting" or age < LOOK_LIMIT):
            return d["state"], age
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return "", 0.0


def gemini_window():
    """Gemini's window. (Its small quick-entry window has another title.)"""
    found = [w for w in winapi.list_windows() if w.exe.lower() == "gemini.exe"]
    return next((w for w in found if w.title == "Gemini"), found[0] if found else None)


def open_gemini(unseen: Unseen, timeout: float = 30):
    """Start the Gemini app, or bring its window back when it only runs in the tray. The person
    does not see it, and it will be minimized when the work is done. Returns the window, or None."""
    exe = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Google", "Gemini", "Gemini.exe")
    if not os.path.exists(exe):
        return None
    prev = winapi.top_level(winapi.foreground())
    winapi.lock_front(True, "start")
    try:
        # Through Explorer, so that it does not end together with this program.
        start_by_explorer(exe, NO_STALL_SWITCH)
        end, w = time.time() + timeout, 0
        while time.time() < end:
            unseen.acted()
            # The window exists for some 25 ms before the app shows it. Made unseen by then, it
            # does not even flash. (The quick-entry window is always on top.)
            for h in winapi.all_windows("gemini.exe", "Chrome_WidgetWin_1"):
                if h in unseen or winapi._title(h) == "Gemini" and not winapi.user32.GetWindowLongW(h, -20) & 8:
                    unseen.hide(h, minimize=True)
                    if not w and winapi.user32.IsWindowVisible(h):
                        w, end = h, time.time() + 2  # it may take the focus once more while it starts
            if w and prev and winapi.top_level(winapi.foreground()) == w:
                winapi.hand_back(prev)
            time.sleep(0.002)
        return winapi.window_info(w) if w else gemini_window()
    finally:
        winapi.lock_front(False, "start")


def overlay_button(texts) -> str:
    """The button that closes the question over Gemini's page, or "" if there is none."""
    texts = [t for t in texts if t]
    return next((button for words, button in OVERLAYS if any(words in t for t in texts)), "")


def click_in(hwnd: int, field) -> None:
    """Give a text field of Gemini's page the page's own focus, so that it takes posted keys. The
    window need not be the active one, and does not become it."""
    r = field.CachedBoundingRectangle
    background.post_click(hwnd, (r.left + r.right) // 2, (r.top + r.bottom) // 2, "left", 1)
    time.sleep(0.2)


def close_panel(hwnd: int, field) -> None:
    """Close the chat-search panel, given its text field."""
    click_in(hwnd, field)
    background.post_combo(hwnd, [0x1B])  # Escape


class Gemini:
    def __init__(self):
        self.u = UIA()
        self.unseen = Unseen()
        self._looked = 0.0
        self.chat = ""  # the id of the question's chat, once it has one
        self.mine = False  # this question started that chat, so it may delete it
        # The question: the chat that was open before it, all chats and the messages in it then, its text
        self._asked = ("", frozenset(), 0, "")
        self._shown = False  # the page has shown the question
        self._sent = 0.0  # when it was sent
        self._tried: set[str] = set()  # chats opened to look for it
        self.cache, self.cache_value = self._cache(), self._cache(P_VALUE)
        self.win = gemini_window()
        if self.win is None:
            print("[Gemini was not open: starting it]", file=sys.stderr)
            self.open()
        self.stalls = NO_STALL_SWITCH not in winapi.command_line(self.win.pid)

    def _cache(self, *more):
        cr = self.u.iuia.CreateCacheRequest()
        for p in (P_NAME, P_TYPE, P_RECT, P_CLASS, P_ENABLED, *more):
            cr.AddProperty(p)
        return cr

    def open(self) -> None:
        self.win = open_gemini(self.unseen)
        if self.win is None:
            raise AskError("The Gemini app is not open, and starting it did not work.")
        self.stalls, self._looked = True, time.time()
        if not self._until(self.input_box, 40):
            raise AskError("Gemini was started, but its page did not load.")

    def close(self) -> None:
        """Leave Gemini's window as it was before."""
        self.unseen.show_all()

    # ------------------------------------------------------------ UI tree

    def keep_drawing(self) -> None:
        """A minimized page takes no input and stands still, and so does one that other windows
        cover completely (if Gemini was started without NO_STALL_SWITCH). Such a window goes on
        unseen, also when that happens in the middle of a run. A visible one stays as it is."""
        now, h = time.time(), self.win.hwnd
        if now - self._looked < 1:
            return
        self._looked = now
        if not winapi.user32.IsWindowVisible(h):
            print("[Gemini was closed: opening it again]", file=sys.stderr)
            self.open()
        elif h in self.unseen:
            self.unseen.hide(h)  # it is still needed
        elif winapi.user32.IsIconic(h) or self.stalls and winapi.fully_covered(h):
            self.unseen.hide(h)
            time.sleep(0.8)  # until the page is up to date again

    def _all(self, cond=None, under=None, value: bool = False):
        # Gemini's (Electron) window briefly fails UI Automation reads while it
        # redraws (COMError 0x80040201), so a failed read is retried a few times.
        self.keep_drawing()
        cond = cond or self.u.iuia.CreateTrueCondition()
        for attempt in range(5):
            try:
                root = raw(under) if under is not None else self.u.iuia.ElementFromHandle(self.win.hwnd)
                arr = root.FindAllBuildCache(4, cond, self.cache_value if value else self.cache)
                found = [Snap(arr.GetElement(i), SNAP_PROPS) for i in range(arr.Length)]
                for e in found if value else ():  # links and pages: their address
                    object.__setattr__(e, "value", raw(e).GetCachedPropertyValue(P_VALUE) or "")
                return found
            except (COMError, OSError):
                if attempt == 4:
                    raise
                time.sleep(0.3)

    def _by_type(self, ctype):
        return self._all(self.u.iuia.CreatePropertyCondition(P_TYPE, ctype))

    def busy(self) -> bool:
        return any(e.CachedName == BUSY_BUTTON for e in self._by_type(UIA_BUTTON))

    def input_box(self):
        edits = self._by_type(UIA_EDIT)
        for e in edits:
            if e.CachedName == INPUT_NAME:
                return e
        for e in edits:  # task mode labels its box differently
            if "ql-editor" in (e.CachedClassName or "") or "textarea" in (e.CachedClassName or ""):
                return e
        return None

    def replies(self):
        return [e for e in self._all() if REPLY_CLASS in (e.CachedClassName or "")]

    def reply_text(self, e) -> str:
        try:
            doc = self.u.iuia.ElementFromHandle(self.win.hwnd)
            docs = [d for d in self._by_type(UIA_DOCUMENT)
                    if d.CachedBoundingRectangle.bottom - d.CachedBoundingRectangle.top > 300]
            for d in docs or [doc]:
                tp = d.GetCurrentPattern(TEXT_PATTERN).QueryInterface(self.u.mod.IUIAutomationTextPattern)
                text = tp.RangeFromChild(raw(e)).GetText(-1)
                if text and text.strip():
                    return _tidy(text)
        except Exception:  # noqa: BLE001
            pass
        parts = [t.CachedName for t in self._all(self.u.iuia.CreatePropertyCondition(P_TYPE, UIA_TEXT), under=e)]
        return _tidy("\n".join(p for p in parts if p))

    def _pattern(self, e, pid: int, name: str):
        return raw(e).GetCurrentPattern(pid).QueryInterface(getattr(self.u.mod, "IUIAutomation%sPattern" % name))

    def _invoke(self, e) -> None:
        self._pattern(e, INVOKE, "Invoke").Invoke()

    def _press(self, e) -> bool:
        """Operate a control in the background: no mouse, no focus change."""
        for how in (lambda: self._invoke(e),
                    lambda: self._pattern(e, TOGGLE, "Toggle").Toggle(),
                    lambda: self._pattern(e, EXPAND, "ExpandCollapse").Expand()):
            try:
                how()
                return True
            except Exception:  # noqa: BLE001  (a control has only some of these patterns)
                continue
        return False

    def _until(self, fn, timeout: float = 10):
        """fn()'s first true result, or its last one after the timeout."""
        start = time.time()
        while True:
            got = fn()
            if got or time.time() - start > timeout:
                return got
            time.sleep(0.3)

    def close_search(self) -> bool:
        """Close the chat-search panel, which covers the chat list and the new-chat link."""
        def box():
            return next((e for e in self._by_type(UIA_EDIT) if e.CachedName == "搜索对话内容"), None)

        for _ in range(3):
            field = box()
            if field is None:
                return True
            close_panel(self.win.hwnd, field)
            if self._until(lambda: box() is None, 3):
                return True
        return False

    def close_overlay(self) -> bool:
        """Close a question that covers the page: nothing else can be read or pressed until then."""
        button = overlay_button(e.CachedName for e in self._by_type(UIA_TEXT))
        for b in self._by_type(UIA_BUTTON) if button else ():
            if b.CachedName == button:
                self._invoke(b)
                print("[closed a question of Gemini's with %s]" % button, file=sys.stderr)
                time.sleep(1.5)
                return True
        return False

    # ------------------------------------------------------------ chats

    def chats(self) -> list[list]:
        """The chat list from top to bottom: [id, title, link, menu button or None]. (A pinned
        chat shows a pin in place of the button.) After the page was loaded these are only the
        first ones: see _more_chats."""
        groups = self._all(self.u.iuia.CreatePropertyCondition(P_NAME, CHAT_LIST))
        rows: list[list] = []
        for e in self._all(under=groups[0], value=True) if groups else ():
            if e.CachedControlType == UIA_LINK:
                m = CHAT_URL.search(e.value)
                rows.append([m.group(1) if m else "", e.CachedName or "", e, None])
            elif rows and e.CachedControlType == UIA_BUTTON and e.CachedName == CHAT_MENU % rows[-1][1]:
                rows[-1][3] = e
        return rows

    def _more_chats(self) -> bool:
        """Scroll the list to its end, so that it loads some more chats. False if there are none."""
        rows = self.chats()
        try:
            self._pattern(rows[-1][2], SCROLL_ITEM, "ScrollItem").ScrollIntoView()
        except (IndexError, COMError, OSError, ValueError):
            return False
        return bool(self._until(lambda: len(self.chats()) > len(rows), 3))

    def _row(self, chat: str):
        return next((r for r in self.chats() if r[0] == chat), None)

    def ids(self) -> set[str]:
        return {row[0] for row in self.chats() if row[0]}

    def chat_id(self) -> str:
        """The id of the chat that is open now; "" for a new one that has not begun."""
        for d in self._all(self.u.iuia.CreatePropertyCondition(P_TYPE, UIA_DOCUMENT), value=True):
            m = CHAT_URL.search(d.value)
            if m:
                return m.group(1)
        return ""

    def find_chat(self, what: str) -> str:
        """The id of the chat that an id, an address or a title stands for."""
        m = CHAT_URL.search(what)
        chat = m.group(1) if m else what
        if self._until(self.chats, 10) and self._row(chat):
            return chat
        while self._more_chats():  # all of them: a title may be there twice
            pass
        rows = self.chats()
        found = [r[0] for r in rows if r[0] == chat] or [r[0] for r in rows if r[0] and r[1] == what]
        if len(found) != 1:
            raise AskError("%s chats in Gemini's list match %r%s" % (
                len(found) or "No", what, ". Use the id: " + ", ".join(found) if found else "."))
        return found[0]

    def open_chat(self, chat: str) -> bool:
        if self.chat_id() == chat:
            return True
        self.close_overlay()
        self.close_search()
        row = self._row(chat)
        while row is None and self._more_chats():
            row = self._row(chat)
        if row is None:
            return False
        self._invoke(row[2])
        return bool(self._until(lambda: self.chat_id() == chat, 15))

    def _asks(self, page: list) -> bool:
        """Does this page show the question?"""
        question = _squeeze(self._asked[3])[:60]
        return any(_squeeze(e.CachedName).startswith(question, 2) for e in page if SAID_CLASS in (e.CachedClassName or ""))

    def here(self) -> bool:
        """Is the question's chat the open one? A new chat gets its id a moment after the question
        was sent: it is one that did not exist before, and it shows the question."""
        now, before, known = self.chat_id(), self._asked[0], self._asked[1]
        if not self.chat and now and (now == before if before else now not in known and self._is_new()):
            self.chat = now
            print("[chat: %s]" % now, file=sys.stderr, flush=True)
        return now == self.chat

    def _is_new(self) -> bool:
        page = self._by_type(UIA_TEXT)
        if any(SAID_CLASS in (e.CachedClassName or "") for e in page):
            return self._asks(page)
        return time.time() - self._sent > 30  # still loading, or Gemini has changed its page

    def _started(self) -> bool:
        """Did the question start this chat, so that it may be deleted? The page shows the question,
        the chat was not in the list before, and it is one of the latest there now. (The list may
        not have held every older chat.)"""
        latest = [r[0] for r in self.chats() if r[3] is not None][:3]
        return self._shown and not self._asked[0] and self.chat not in self._asked[1] and self.chat in latest

    def _answers(self, page: list, n_before: int, waited: float) -> list:
        """The part of the page below the last message to Gemini: the question, or a screenshot
        that was posted after it. Nothing as long as the page does not show the question."""
        said = [i for i, e in enumerate(page) if SAID_CLASS in (e.CachedClassName or "")]
        asked = self._asks(page)
        self._shown = self._shown or asked and len(said) > self._asked[2]
        if asked and self._shown:
            return page[said[-1] + 1:]
        replies = [i for i, e in enumerate(page) if REPLY_CLASS in (e.CachedClassName or "")]
        return page[replies[n_before]:] if waited > 60 and len(replies) > n_before else []

    def in_use(self) -> bool:
        """Is the person working in Gemini's window right now?"""
        return winapi.top_level(winapi.foreground()) == self.win.hwnd and winapi.person_idle() < IN_USE

    def wait_for_turn(self, timeout: float = 600) -> None:
        """Do not take the window away from the person, or from a screenshot on its way to a chat."""
        start, told = time.time(), False
        while self.in_use() or look_state()[0] == "waiting":
            if not told:
                print("[Gemini's window is in use: waiting]", file=sys.stderr, flush=True)
                told = True
            if time.time() - start > timeout:
                raise AskError("The person is using Gemini's window. Try again later.")
            time.sleep(1)

    def _come_back(self, since: float) -> float:
        """Another chat is open: the person opened it, or the search for the chat of a screenshot
        did. Open the question's chat again once nobody needs the other one. Returns since when it
        has been waiting for that."""
        if self.in_use() or look_state()[0] == "waiting":
            return time.time()
        if time.time() - since > 6:
            chat = self.chat or self._asked[0]
            if not chat:  # it had no address yet: it is one of the latest, and here() knows it by the question
                new = [r[0] for r in self.chats() if r[0] and r[3] is not None][:3]
                chat = next((c for c in new if c not in self._asked[1] | self._tried), "")
                self._tried.add(chat)
            if chat and self.open_chat(chat):
                return 0.0
        if time.time() - since > 120:
            raise AskError("Gemini's window shows another chat, and the question's chat %s" % (
                "could not be opened again (id %s)." % self.chat if self.chat else "had no address yet. It is in the chat list."))
        return since

    # ------------------------------------------------------------ actions

    def new_chat(self, wait: float = 120) -> None:
        # While a reply or task is still running (in another chat, say) Gemini may show
        # a layout without the new-chat link, so wait for it instead of giving up.
        start = time.time()
        while True:
            self.close_overlay()
            self.close_search()
            link = next((e for e in self._by_type(UIA_LINK)
                         if e.CachedName in (NEW_CHAT, "Gemini – " + NEW_CHAT)), None)
            if link is not None:
                self._invoke(link)
                break
            if time.time() - start > wait:
                raise AskError("Could not find the new-chat link%s." % (
                    " (Gemini is still busy answering)" if self.busy() else ""))
            time.sleep(1.5)
        time.sleep(0.5)
        if not self._until(lambda: not self.replies() and self.input_box() is not None):
            raise AskError("The new chat did not open.")

    def _mode_button(self):
        # It is not there yet while the page is loading.
        found = self._until(lambda: [e for e in self._by_type(UIA_BUTTON) if (e.CachedName or "").startswith(MODE_BUTTON)])
        if not found:
            raise AskError("Could not find the mode (model) menu.")
        return found[0]

    def _open_modes(self) -> list:
        """Open the mode menu and return its entries."""
        for _ in range(3):  # a page that is still loading shows the button before it works
            self._press(self._mode_button())
            items = self._until(lambda: self._by_type(UIA_RADIO), 5)
            if items:
                return items
        raise AskError("The mode (model) menu did not open.")

    def _close_modes(self) -> None:
        try:
            self._pattern(self._mode_button(), EXPAND, "ExpandCollapse").Collapse()
        except Exception:  # noqa: BLE001  (already closed)
            pass

    def modes(self) -> list[str]:
        """Open the mode menu, list its entries, close it."""
        items = [e.CachedName for e in self._open_modes() + self._by_type(UIA_MENUITEM) if e.CachedName]
        self._close_modes()
        return items

    def pick_mode(self, name: str) -> str:
        names = next((p for p in MODE_NAMES if name.lower() in (n.lower() for n in p)), (name,))

        def wanted(label):
            return any(n.lower() in label.lower() for n in names)

        def current():
            return self._mode_button().CachedName or ""

        if wanted(current()):
            return current()
        for e in self._open_modes():
            n = (e.CachedName or "").replace("已选中 ", "")
            if wanted(n):
                self._press(e)
                if not self._until(lambda: wanted(current())):
                    raise AskError("Gemini did not switch to the mode %r." % n)
                return n
        self._close_modes()
        raise AskError("No mode matching %r in the menu." % name)

    def mode(self) -> str:
        """The model that is chosen now, "" if this page does not show it."""
        try:
            m = re.search("“(.+?)”", self._mode_button().CachedName or "")
        except AskError:
            return ""
        return m.group(1) if m else ""

    def put_back(self, chat: str, mode: str) -> None:
        """Show the chat and the model again that the window showed before the question."""
        try:
            if self.in_use():
                return
            if mode:
                self.pick_mode(mode)
            if chat:
                self.open_chat(chat)
        except (AskError, COMError, OSError, ValueError):
            pass  # not worth a word: the answer is there

    def _wait_for(self, match, timeout: float = 10) -> list:
        """Elements for which match(e) holds; waits for them, as the page may still be drawing."""
        return self._until(lambda: [e for e in self._all() if match(e)], timeout)

    def task_mode(self, folder: str) -> str:
        """In a new chat: switch to 任务 (task) mode and pick one of the connected folders."""
        def chips():
            return [e for e in self._all() if "folder-chip" in (e.CachedClassName or "")]

        chip = chips()
        for _ in range(3):  # a page that is still loading shows the switch before it works
            if chip:  # pressing it again in task mode could switch it off
                break
            seg = self._wait_for(lambda e: (e.CachedName or "").strip() == "任务"
                                 and "segmented" in (e.CachedClassName or ""))
            if not seg:
                raise AskError("Task mode is not offered here (start a new chat with --new).")
            self._press(seg[0])
            chip = self._until(chips, 5)
        if not chip:
            raise AskError("Could not find the folder button of task mode.")
        time.sleep(0.3)
        self._press(chip[0])
        items = self._wait_for(lambda e: "folder-menu-item" in (e.CachedClassName or ""))
        names = [e.CachedName or "" for e in items]
        exact = [i for i, n in enumerate(names) if n.split(" ")[0].lower() == folder.lower()]
        loose = [i for i, n in enumerate(names) if folder.lower() in n.lower()]
        for i in (exact + loose)[:1]:
            self._press(items[i])
            self._until(lambda: not any("folder-menu-item" in (e.CachedClassName or "") for e in self._all()), 5)
            return names[i]
        raise AskError("No connected folder matches %r. Connected: %s" % (folder, "; ".join(names)))

    def delete_chat(self, chat: str) -> bool:
        """Delete the chat with this id through its menu in the chat list (删除, then confirm). It
        need not be the open one. Tries up to four times: the list may be re-sorting itself right
        after a reply, and then an attempt stops before anything is deleted."""
        for attempt in range(4):
            if attempt:
                time.sleep(1)
            if self._delete_once(chat):
                return True
        return False

    def _delete_once(self, chat: str) -> bool:
        def row():
            return self._row(chat)

        def delete_items():
            return [e for e in self._by_type(UIA_MENUITEM) if "删除" in (e.CachedName or "")]

        def confirm_buttons():
            return [e for e in self._by_type(UIA_BUTTON) if (e.CachedName or "").strip() == "删除"]

        def question():
            return any((e.CachedName or "").strip() == DELETE_QUESTION for e in self._by_type(UIA_TEXT))

        def is_open(button):
            return self._pattern(button, EXPAND, "ExpandCollapse").CurrentExpandCollapseState == 1

        found = row() if chat else None
        if found is None:
            return False
        try:
            self._pattern(found[2], SCROLL_ITEM, "ScrollItem").ScrollIntoView()
            time.sleep(0.5)
        except Exception:  # noqa: BLE001
            pass
        found = row()
        if found is None or found[3] is None:
            return False
        if delete_items() or confirm_buttons():
            return False  # some other menu or question is open: not ours to answer
        others = self.ids() - {chat}
        if not self._press(found[3]):
            return False
        items = self._until(delete_items, 5)
        try:  # the open menu must be the one of this very chat
            now = row()
            right = bool(items) and now is not None and now[3] is not None and is_open(now[3])
        except (COMError, OSError):
            right = False
        if not right:
            background.post_combo(self.win.hwnd, [0x1B])  # Escape
            return False
        confirm = self._until(confirm_buttons, 5) if self._press(items[0]) else []
        if not confirm or not self._until(question, 2) or not self._press(confirm[-1]):
            background.post_combo(self.win.hwnd, [0x1B])
            return False

        def gone():
            # The list is empty for a moment while Gemini redraws it, so a missing chat proves
            # nothing until the others are back.
            now = self.ids()
            return chat not in now and len(now & others) >= len(others) * 0.6

        return bool(self._until(gone, 10) and (time.sleep(0.5) or gone()))

    def send(self, text: str, new: bool = False) -> None:
        """Put the question into the input box and press 发送 (send), all in the background. With
        new it goes into a chat of its own: the open one must not have begun yet."""
        def in_box():
            box = self.input_box()
            return _squeeze(self._pattern(box, VALUE, "Value").CurrentValue) if box is not None else ""

        def send_button():
            return [e for e in self._by_type(UIA_BUTTON) if (e.CachedName or "").strip() == SEND_BUTTON]

        box = self.input_box()
        if box is None:
            raise AskError("Could not find Gemini's input box.")
        if self.busy():
            raise AskError("Gemini is still answering in this chat.")
        if send_button():  # the button is only there while the box holds something
            raise AskError("Gemini's input box already holds a draft. Send or clear it first, or use --new.")
        before, known = self.chat_id(), frozenset(self._until(self.ids, 5) or ())
        if new and (before or self.replies()):
            raise ChatMoved("Another chat was opened in Gemini's window before the question was sent.")
        want = _squeeze(text)
        self._pattern(box, VALUE, "Value").SetValue(text)
        if not self._until(lambda: in_box() == want, 15):
            raise AskError("The question did not arrive in Gemini's input box.")
        button = self._until(send_button)
        if self.chat_id() != before:
            if in_box() == want:
                self._pattern(self.input_box(), VALUE, "Value").SetValue("")
            raise ChatMoved("Another chat was opened in Gemini's window before the question was sent.")
        said = sum(SAID_CLASS in (e.CachedClassName or "") for e in self._by_type(UIA_TEXT))
        self.chat, self.mine, self._shown, self._asked = "", False, False, (before, known, said, text)
        self._sent, self._tried = time.time(), set()
        if not button or not self._press(button[-1]):
            raise AskError("Could not find Gemini's send button. The question is still in the input box.")
        if not self._until(lambda: in_box() != want, 15):
            raise AskError("Gemini did not take the question. It is still in the input box.")

    def _permission(self, buttons: dict, allow_remote: bool, asked: float) -> float:
        """Gemini asks for a permission. Its remote computer is allowed or declined as the caller
        wants; anything else is for the person. Returns since when that has been waiting."""
        if ALLOW_IN_CHAT in buttons:
            self._invoke(buttons[ALLOW_IN_CHAT if allow_remote else DENY])
            print("[Gemini asked to run code on its remote computer: %s]" % (
                "allowed for this chat" if allow_remote else "declined; --allow-remote allows it"), file=sys.stderr, flush=True)
            time.sleep(1.5)
            return 0.0
        if not asked:
            print("[Gemini asks for a permission. Open its window and answer.]", file=sys.stderr, flush=True)
            return time.time()
        if time.time() - asked > PERMISSION_WAIT:
            raise AskError("Gemini is waiting for a permission that only the person can give. The chat stays open: "
                           "open the Gemini window and answer there.")
        return asked

    def wait_reply(self, n_before: int, timeout: float, allow_remote: bool = False) -> str:
        # Done = below the question a reply with real text, no "停止回答" button, and below that
        # reply the thumbs-up button that Gemini adds to a complete one. (The first part of a reply
        # has one too if Gemini asked for a permission.) Should it be missing, the text must stay
        # unchanged for a while instead. (While a model is still thinking the reply is empty
        # and some modes show no stop button, so "no stop button" alone is not enough.)
        # A reply that ends with a screenshot code is not the last one: the picture comes as the
        # next message, and Gemini goes on below it.
        start, asked, away, answering = time.time(), 0.0, 0.0, time.time()
        last_text, same_since = None, None
        limit = timeout if timeout > 0 else float("inf")  # 0 = no limit
        while time.time() - start < limit:
            waited = time.time() - start
            time.sleep(0.5 if waited < 120 else 1 if waited < 600 else 2)
            try:
                known = self.chat
                if not self.here():
                    last_text, same_since, answering = None, None, time.time()
                    away = self._come_back(away or time.time())
                    continue
                away = 0.0
                page = self._all()  # one read per look; everything below is taken from it
                if overlay_button(e.CachedName for e in page if e.CachedControlType == UIA_TEXT):
                    self.close_overlay()
                    continue
                below = self._answers(page, n_before, waited)
                reps = [e for e in below if REPLY_CLASS in (e.CachedClassName or "")]
                # (The buttons of a question that has been answered stay on the page, greyed out.)
                buttons = [((e.CachedName or "").strip(), e) for e in page
                           if e.CachedControlType == UIA_BUTTON and e.CachedIsEnabled]
                names = [name for name, _ in buttons]
                order = [REPLY_CLASS in (e.CachedClassName or "") for e in below
                         if REPLY_CLASS in (e.CachedClassName or "") or (e.CachedName or "").strip() == RATE_BUTTON]
                busy, complete = BUSY_BUTTON in names, bool(order) and not order[-1]  # the page from top to bottom
                text = self.reply_text(reps[-1]) if reps else ""
                if not self.here():  # it changed while it was read
                    continue
                if known and not self.mine:
                    self.mine = self._started()
                if DENY in names:
                    asked = self._permission(dict(buttons), allow_remote, asked)
                    last_text, same_since = None, None
                    continue
            except AskError:
                raise
            except Exception:  # noqa: BLE001  (the page changed while it was read)
                last_text, same_since = None, None
                continue
            if reps or busy:
                answering = time.time()
            elif time.time() - answering > 300:
                raise AskError("Gemini did not start answering (was the question sent?).")
            real = text.replace("\ufffc", "").strip()
            code = LOOK_CODE.search(text)
            state, age = look_state(code.group(1)) if code else ("", 0.0)
            if busy or not real or text != last_text or state == "waiting" or state == "posted" and age < 90:
                last_text, same_since = text, time.time()
                continue
            if time.time() - same_since >= (0.4 if complete else 8):
                return text
        raise AskError("No complete reply after %d s. Gemini may still be working: the chat stays open "
                       "in the Gemini window." % timeout)


def _squeeze(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def _looks_garbled(text: str) -> bool:
    """True when most of the text is "?": what Windows PowerShell 5.1 sends for
    characters it could not encode (it pipes to programs as ASCII by default)."""
    chars = [c for c in text if not c.isspace()]
    q = chars.count("?")
    return q >= 3 and q >= 0.3 * len(chars) and all(ord(c) < 128 for c in chars)


def _tidy(text: str) -> str:
    lines = [ln.rstrip() for ln in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    out: list[str] = []
    for ln in lines:
        if ln or (out and out[-1]):
            out.append(ln)
    return "\n".join(out).strip()


def build_question(prompt: str, files: list[str]) -> str:
    parts = [prompt.strip()]
    for path in files:
        with open(path, encoding="utf-8", errors="replace") as f:
            body = f.read(MAX_FILE_CHARS + 1)
        cut = len(body) > MAX_FILE_CHARS
        parts.append("\n===== 文件 %s%s =====\n%s" % (path, "（已截断）" if cut else "", body[:MAX_FILE_CHARS]))
    return "\n".join(parts)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="gsa", description="gsa (Gemini SubAgent): ask the Gemini desktop app and print its reply.")
    ap.add_argument("prompt", nargs="?", help='the question, or "-" to read it from stdin')
    ap.add_argument("--new", action="store_true", help="start a new chat first")
    ap.add_argument("--chat", metavar="ID", help="go on in this chat: its id (printed as [chat: ...]), address or title")
    ap.add_argument("--file", action="append", default=[], help="add a text file to the question (repeatable)")
    ap.add_argument("--mode", help="pick the model whose menu entry contains this text")
    ap.add_argument("--modes", action="store_true", help="list the entries of the model menu and exit")
    ap.add_argument("--timeout", type=float, default=3600,
                    help="seconds to wait for the reply (default 3600 = 1 hour; 0 = no limit)")
    ap.add_argument("--task", metavar="FOLDER",
                    help="use 任务 (task) mode with this connected folder, e.g. Desktop (implies --new)")
    ap.add_argument("--allow-remote", action="store_true",
                    help="let Gemini run code on its remote computer (in Google's cloud, with network access) when it "
                         "asks; what it read from your files may go there. Without this it is declined")
    ap.add_argument("--cleanup", action="store_true",
                    help="delete the chat after the reply is read (only a chat that this question started)")
    ap.add_argument("--delete-chat", action="append", default=[], metavar="ID",
                    help="delete the chat with this id, address or title (repeatable) and exit")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    g = None
    try:
        g = Gemini()
        if args.delete_chat:
            bad = 0
            g.wait_for_turn()
            for t in args.delete_chat:
                ok = g.delete_chat(g.find_chat(t))
                print("%s: %s" % ("deleted" if ok else "NOT deleted", t))
                bad += not ok
            return 1 if bad else 0
        if args.modes:
            print("\n".join(g.modes()))
            return 0
        if not args.prompt:
            ap.error("give a question")
        if args.chat and (args.new or args.task):
            ap.error("--chat goes on in an existing chat; --new and --task start one")
        prompt = sys.stdin.read() if args.prompt == "-" else args.prompt
        if _looks_garbled(prompt):
            raise AskError(
                "The question arrived as question marks: its characters were lost before gsa got them. "
                "Windows PowerShell 5.1 pipes text to programs as ASCII; run "
                "$OutputEncoding = [System.Text.UTF8Encoding]::new($false) first, or use --file.")
        question = build_question(prompt, args.file)
        g.wait_for_turn()
        home, mode = g.chat_id(), g.mode() if args.mode and args.cleanup else ""
        chat = g.find_chat(args.chat) if args.chat else "" if args.new or args.task else home
        for attempt in range(3):
            try:
                if args.new or args.task or attempt and not chat:
                    g.new_chat()
                elif chat and not g.open_chat(chat):
                    raise AskError("The chat %s did not open." % chat)
                if args.task:
                    print("[task folder: %s]" % g.task_mode(args.task), file=sys.stderr)
                if args.mode:
                    print("[mode: %s]" % g.pick_mode(args.mode), file=sys.stderr)
                n_before = len(g.replies())
                g.send(question, new=bool(args.new or args.task))
                break
            except ChatMoved:
                if attempt == 2:
                    raise
        reply = g.wait_reply(n_before, args.timeout, args.allow_remote)
        if args.cleanup:
            g._until(lambda: look_state()[0] != "waiting", 60)  # a search for a chat would get in the way
            ok = g.mine and g.delete_chat(g.chat)
            print("[chat %s: %s]" % ("deleted" if ok else "NOT deleted" if g.mine else
                                     "NOT deleted, as this question did not start it", g.chat), file=sys.stderr)
            if ok:
                g.put_back(home, mode)
    except AskError as ex:
        print("ERROR: %s" % ex, file=sys.stderr)
        return 2
    finally:
        if g is not None:
            g.close()

    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    out_dir = os.path.join(base, "state", "ask")
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, time.strftime("%Y%m%d-%H%M%S") + ".md")
    with open(path, "w", encoding="utf-8") as f:
        f.write("# Q\n\n%s\n\n# A\n\n%s\n" % (question[:4000], reply))
    print(reply)
    print("\n[saved: %s]" % path, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
