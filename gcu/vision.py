"""Real screenshots for the model, through the Gemini chat itself.

Gemini drops pictures that a tool returns, and it cannot open image links. It
does see pictures pasted into its own chat. So `look` queues a screenshot and
gives the model a short code to put in its reply. The Gemini window on this PC
then finds the chat that holds the code (see _find_chat), waits until the
reply has ended, captures the screen, labels it with the item numbers of a
fresh observation and pixel rulers, and pastes it into that chat as the next
message. The model continues the task in its next reply, seeing the picture.
All of it happens in the background: Gemini's window may be minimized or covered, and it does
not come to the front.

A screenshot only ever goes into a chat that shows its code. If no chat on this
PC does, nothing is posted, the next tool result tells the model so, and Gemini's
window goes back to the chat that was open before the search. state/look.json says
what became of the latest screenshot; gsa (ask.py) waits for it.

Limits: at most MAX_POSTS screenshots per 10 minutes; nothing is posted while
control is paused or while the person has unsent text in Gemini's input box.
"""

from __future__ import annotations

import io
import json
import os
import secrets
import threading
import time
from concurrent.futures import TimeoutError as FutureTimeout
from collections import deque
from dataclasses import replace

from _ctypes import COMError

from PIL import Image, ImageDraw, ImageFont

from . import background, clipboard, winapi
from .ask import (CHAT_URL, CODE_WORD, LOOK_FILE, NEW_CHAT, NO_STALL_SWITCH, SEND_BUTTON, _squeeze, click_in,
                  close_panel, gemini_window, look_state, open_gemini, overlay_button)
from .observe import Snap, grab, raw

# UI Automation on Gemini's (Electron) window fails for a moment while it redraws:
# COMError 0x80040201, or ValueError (a NULL pointer) for a control that has just gone.
# Such errors are retried instead of ending the look.
TRANSIENT = (COMError, OSError, ValueError)

BUSY_BUTTON = "停止回答"  # shown by Gemini while it is answering
INPUT_NAME = "为 Gemini 输入提示"  # the chat input box
PLACEHOLDERS = ("问问 Gemini", "描述任务")  # shown while the box is empty (chat / task mode)
MAX_POSTS = 30
REMOVE = "移除附件"  # takes a picture out of the input box again
SEARCH = "搜索对话内容"  # Gemini's chat search (button, then the search box)
CHAT_LIST = "近期对话"  # sidebar group that lists the chats
PINNED = "固定的对话"  # marker of a pinned chat in that list
FIND_TIMEOUT = 300  # at most this long in all (mostly waiting for a long reply to end)
WENT_ON = "went on"  # Gemini went on working instead of waiting for the picture
MOVED = "moved"  # another chat was opened meanwhile
UIA_BUTTON, UIA_EDIT, UIA_LINK, UIA_TEXT, UIA_DOCUMENT = 50000, 50004, 50005, 50020, 50030
UIA_NAME, UIA_TYPE, UIA_INVOKE, UIA_VALUE, UIA_SCROLL_ITEM = 30005, 30003, 10000, 10002, 10017
UIA_VALUE_NOW = 30045  # the text in a field, the address of a link or a page


class LookError(Exception):
    pass


class ScreenPoster:
    def __init__(self, desktop, log):
        self.d = desktop
        self.log = log
        self._lock = threading.Lock()
        self._pending = False
        self._recent: deque[float] = deque()
        self._whole = False
        self._code = ""
        self._notice = ""
        self._went_on = False  # the model made another call after asking for the screenshot
        self._opened = False  # Gemini's window was opened for this screenshot
        if look_state()[0] == "waiting":
            self._tell("failed")  # the server was stopped in the middle of it

    # ------------------------------------------------------------ requests

    def request(self, whole_screen: bool = False) -> str:
        with self._lock:
            now = time.time()
            while self._recent and now - self._recent[0] > 600:
                self._recent.popleft()
            if self._pending:
                self._went_on = False
                return ("A screenshot is already queued. End your reply now and include the code %s %s in it."
                        % (CODE_WORD, self._code))
            if len(self._recent) >= MAX_POSTS:
                raise LookError("Already %d screenshots in the last 10 minutes. Use observe (text) for now." % MAX_POSTS)
            self._pending = True
            self._recent.append(now)
            self._whole, self._went_on = whole_screen, False
            self._code = "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(6))
            self._tell("waiting")
        threading.Thread(target=self._run, name="gcu-look", daemon=True).start()
        return "Screenshot of %s queued. Code: %s %s. Finish this reply with a short sentence that includes the code." % (
            "the whole screen" if whole_screen else "the active window", CODE_WORD, self._code)

    def take_notice(self) -> str:
        """A message for the model about a screenshot that could not be delivered (once)."""
        with self._lock:
            notice, self._notice = self._notice, ""
        return notice

    def went_on(self) -> str:
        """The model made another call. If a screenshot is queued: a reminder for it, once."""
        with self._lock:
            if not self._pending or self._went_on:
                return ""
            self._went_on = True
            return ("NOTE: the screenshot you asked for is sent only once you end your reply with a short sentence "
                    "that contains its code (%s %s). Just go on if you no longer need it." % (CODE_WORD, self._code))

    def _tell(self, state: str) -> None:
        """Say in state/look.json what has become of the screenshot: waiting, posted or failed."""
        try:
            with open(LOOK_FILE + ".new", "w", encoding="utf-8") as f:
                json.dump({"code": self._code, "state": state, "time": time.time()}, f)
        except OSError as ex:
            self.log("LOOK could not write %s: %r" % (os.path.basename(LOOK_FILE), ex))
            return
        for _ in range(20):
            try:
                os.replace(LOOK_FILE + ".new", LOOK_FILE)
                return
            except OSError:  # it is being read right now
                time.sleep(0.05)

    def _run(self) -> None:
        self._opened, outcome = False, "failed"
        try:
            time.sleep(2.5)
            how = self._find_chat(FIND_TIMEOUT)
            for _ in range(12):
                if how == WENT_ON:
                    self.log("LOOK dropped: Gemini went on without waiting for the picture")
                    return
                if not how:
                    self.log("LOOK gave up: no chat on this PC shows code %s (nothing was posted)" % self._code)
                    with self._lock:
                        self._notice = (
                            "NOTE: the screenshot for %s %s was NOT delivered: the Gemini app on the PC could not find "
                            "this chat. Do not wait for it; use observe (text) to see the screen instead."
                            % (CODE_WORD, self._code))
                    return
                result = self._on_worker(self._post)
                if result == MOVED:
                    how = self._find_chat(60)
                elif result != "input-busy":
                    outcome = "failed" if result.startswith("skipped") else "posted"
                    self.log("LOOK %s (%s)" % (result, how))
                    return
                else:
                    time.sleep(10)
            self.log("LOOK gave up: the Gemini input box kept unsent text")
        except Exception as ex:  # noqa: BLE001
            self.log("LOOK error: %r" % ex)
        finally:
            self._tell(outcome)
            g = gemini_window()
            if g is not None:
                self.d.unseen.show(g.hwnd)
            with self._lock:
                self._pending = False

    def _on_worker(self, fn, *args, timeout: float = 90):
        pool = self.d._pool
        fut = pool.submit(fn, *args)
        try:
            return fut.result(timeout=timeout)
        except FutureTimeout:
            if not fut.cancel():  # it was running, not just queued behind another job
                self.d.drop_worker(pool)
            raise

    # ------------------------------------------------------------ finding the chat

    def _find_chat(self, timeout: float) -> str:
        """Wait until the open chat in the Gemini window shows the code and has finished
        answering. When the open chat is another one, look elsewhere once, cheapest
        first, and then stop looking:
        1. after 6 s: the most recently active pinned chat and the most recently active
           other chat (the chat in use moves to the top of its part of the list), then
           Gemini's chat search for the code;
        2. after 15 s more: the same again (the reply may have been slow);
        3. then: refresh the chat list once (a chat started on the phone may not be
           listed yet) and open the first three chats of each part.
        A search that finds nothing ends in the chat that was open before it. Nothing is
        searched if the open chat was answering, ended without the code, and the model
        had made other calls after the look: it does not wait for the picture then.
        Returns how the chat was found, WENT_ON, or "" when it was not (or on timeout)."""
        start = time.time()
        ready_since = other_since = None
        next_look = start + 6  # give the reply time to end before looking elsewhere
        step, home, answered, found = 0, None, False, ""
        try:
            while time.time() - start < timeout:
                state = self._on_worker(self._chat_state)
                now = time.time()
                if state != "other":
                    other_since = None
                if state != "ready":
                    ready_since = None
                if state == "busy":
                    answered = answered or not step
                elif state == "ready":
                    ready_since = ready_since or now
                    if now - ready_since >= 2.0:
                        found = "chat found by its code"
                        return found
                elif state == "other":
                    other_since = other_since or now
                    if answered and self._went_on and not step:
                        if now - other_since >= 4:
                            return WENT_ON
                    elif now >= next_look:
                        if not self._on_worker(self._may_leave):
                            next_look = now + 5
                            continue
                        if not step:
                            home = self._on_worker(self._open_id)
                        step += 1
                        if step <= 2:
                            if self._on_worker(self._scan_chats, 1) or self._on_worker(self._search_chat):
                                continue  # the code chat is open now: wait for its reply to end
                            next_look = time.time() + 15
                        else:
                            self._on_worker(self._refresh_list, timeout=60)
                            if self._on_worker(self._scan_chats, 3):
                                continue
                            return ""  # looked everywhere once: give up
                time.sleep(1.0)
            return ""
        finally:
            if home is not None and not found:
                self._on_worker(self._go_back, home)

    def _address(self, e) -> str:
        """The id of the chat that a link or a page leads to."""
        m = CHAT_URL.search(raw(e).GetCurrentPropertyValue(UIA_VALUE_NOW) or "")
        return m.group(1) if m else ""

    def _open_id(self) -> str | None:
        """The id of the open chat ("" for a new one), or None if that cannot be told."""
        try:
            g = self._gemini()
            pages = self._elements(g.hwnd, UIA_DOCUMENT) if g is not None else []
            return next(filter(None, map(self._address, pages)), "") if pages else None
        except TRANSIENT:
            return None

    def _may_leave(self) -> bool:
        """Another chat may be opened: the person is not using Gemini's window right now, and
        nothing is typed into the box of this chat."""
        try:
            g = self._gemini()
            if g is None or winapi.top_level(winapi.foreground()) == g.hwnd and winapi.person_idle() < 60:
                return False
            self._close_search(g.hwnd)
            return self._input_empty(g.hwnd)
        except TRANSIENT:
            return False

    def _go_back(self, chat: str) -> None:
        """Open the chat with this id again ("" stands for a new one)."""
        for _ in range(6):
            try:
                g = self._gemini()
                if g is None or self._open_id() == chat:
                    return
                self._close_search(g.hwnd)
                links = self._chat_links(g.hwnd) if chat else [
                    e for e in self._elements(g.hwnd, UIA_LINK) if (e.CachedName or "").endswith(NEW_CHAT)]
                link = next((e for e in links if not chat or self._address(e) == chat), None)
                if link is not None:
                    self._press(link)
                    if self._wait(lambda: self._open_id() == chat, 8):
                        return
                elif links:  # the list shows only its first part until it is scrolled to the end
                    raw(links[-1]).GetCurrentPattern(UIA_SCROLL_ITEM).QueryInterface(
                        self.d.uia.mod.IUIAutomationScrollItemPattern).ScrollIntoView()
            except TRANSIENT:
                pass
            time.sleep(1.0)
        self.log("LOOK could not go back to the chat that was open before")

    def _gemini(self):
        w = gemini_window()
        if w is None:
            return None
        covered = NO_STALL_SWITCH not in winapi.command_line(w.pid) and winapi.fully_covered(w.hwnd)
        if w.minimized or covered:  # its page stands still then
            new = w.hwnd not in self.d.unseen
            if not self.d.unseen.hide(w.hwnd) and w.minimized:
                winapi.show_behind(w.hwnd)
            if new:
                time.sleep(0.6)
        return winapi.window_info(w.hwnd)

    def _root(self, hwnd):
        return self.d.uia.iuia.ElementFromHandle(hwnd)

    def _find_all(self, element, prop, value):
        uia = self.d.uia
        for attempt in range(3):
            try:
                arr = raw(element).FindAllBuildCache(4, uia.iuia.CreatePropertyCondition(prop, value), uia.cache)
                return [Snap(arr.GetElement(i)) for i in range(arr.Length)]
            except TRANSIENT:
                if attempt == 2:
                    raise
                time.sleep(0.2)

    def _elements(self, hwnd, control_type):
        return self._find_all(self._root(hwnd), UIA_TYPE, control_type)

    def _busy(self, hwnd) -> bool:
        return any(e.CachedName == BUSY_BUTTON for e in self._elements(hwnd, UIA_BUTTON))

    def _chat_text(self, hwnd) -> str:
        return "\n".join(e.CachedName or "" for e in self._elements(hwnd, UIA_TEXT))

    def _chat_state(self) -> str:
        """busy / ready (the open chat shows the code) / other / missing / unknown."""
        try:
            g = self._gemini()
            if g is None:  # closed, or only in the tray
                if not self._opened:
                    self._opened = True
                    self.log("LOOK opened Gemini, whose window was closed")
                    open_gemini(self.d.unseen)
                return "missing"
            if self._close_overlay(g.hwnd):
                return "unknown"
            if self._busy(g.hwnd):
                return "busy"
            return "ready" if self._code in self._chat_text(g.hwnd) else "other"
        except TRANSIENT:
            return "unknown"  # the caller just polls again

    def _close_overlay(self, hwnd) -> bool:
        """Close a question that Gemini has laid over the chat."""
        button = overlay_button(e.CachedName for e in self._elements(hwnd, UIA_TEXT))
        for b in self._elements(hwnd, UIA_BUTTON) if button else ():
            if b.CachedName == button:
                self._press(b)
                self.log("LOOK closed a question of Gemini's with %s" % button)
                time.sleep(1.5)
                return True
        return False

    def _chat_links(self, hwnd, each: int = 0):
        """Sidebar chat links. The list shows the pinned chats, then the others, each
        part by recent activity. With each: only so many from the top of each part."""
        groups = self._find_all(self._root(hwnd), UIA_NAME, CHAT_LIST)
        if not groups:
            return []
        links = self._find_all(groups[0], UIA_TYPE, UIA_LINK)
        marks = [e.CachedBoundingRectangle for e in self._find_all(groups[0], UIA_NAME, PINNED)]
        pinned, others = [], []
        for e in links:
            r = e.CachedBoundingRectangle
            is_pinned = any(r.top <= (m.top + m.bottom) // 2 <= r.bottom for m in marks)
            (pinned if is_pinned else others).append(e)
        return pinned[:each or None] + others[:each or None]

    def _scan_chats(self, each: int) -> bool:
        """Open sidebar chats one by one (see _chat_links) until one shows the code."""
        try:
            g = self._gemini()
            if g is None or self.d.pause.check():
                return False
            for e in self._chat_links(g.hwnd, each):
                if self.d.pause.check():
                    return False
                before = self._chat_text(g.hwnd)
                try:
                    e.GetCurrentPattern(UIA_INVOKE).QueryInterface(self.d.uia.mod.IUIAutomationInvokePattern).Invoke()
                except Exception:  # noqa: BLE001
                    continue
                last = None
                for _ in range(8):  # at most 4 s per chat
                    time.sleep(0.5)
                    text = self._chat_text(g.hwnd)
                    if self._code in text:
                        self.log("LOOK found code %s in chat \"%s\"" % (self._code, e.CachedName))
                        return True
                    if text and text != before and text == last:
                        break  # this chat has loaded and does not show the code
                    last = text
            return False
        except TRANSIENT:
            return False  # scanned again later

    def _refresh_list(self) -> bool:
        """Reload the Gemini page (Ctrl+R) so its chat list is fetched again. Only while
        Gemini is idle with an empty input box."""
        g = self._gemini()
        if g is None or self.d.pause.check():
            return False
        try:
            if self._busy(g.hwnd) or not self._input_empty(g.hwnd):
                return False
        except TRANSIENT:
            return False
        box = self._input_box(g.hwnd)
        if box is None:
            return False
        click_in(g.hwnd, box)
        background.post_combo(g.hwnd, [0x11, 0x52])  # Ctrl+R
        self.log("LOOK reloaded Gemini to refresh its chat list")
        for _ in range(30):  # wait until the list is back
            time.sleep(1.0)
            try:
                if self._chat_links(g.hwnd):
                    time.sleep(1.0)
                    return True
            except TRANSIENT:
                pass
        return False

    def _press(self, e) -> None:
        raw(e).GetCurrentPattern(UIA_INVOKE).QueryInterface(self.d.uia.mod.IUIAutomationInvokePattern).Invoke()

    def _set_text(self, e, text: str) -> None:
        raw(e).GetCurrentPattern(UIA_VALUE).QueryInterface(self.d.uia.mod.IUIAutomationValuePattern).SetValue(text)

    def _search_box(self, hwnd):
        return next((e for e in self._elements(hwnd, UIA_EDIT) if e.CachedName == SEARCH), None)

    def _search_chat(self) -> bool:
        """Look for the code with Gemini's chat search and open the chat that has it.
        Returns True only when the open chat then shows the code."""
        g = self._gemini()
        if g is None or self.d.pause.check():
            return False
        found = False
        try:
            found = self._search(g.hwnd)
        except TRANSIENT:
            pass  # searched again later
        if not found:
            self._close_search(g.hwnd)
        return found

    def _search(self, hwnd) -> bool:
        box = self._search_box(hwnd)
        if box is None:
            btn = next((e for e in self._elements(hwnd, UIA_BUTTON) if e.CachedName == SEARCH), None)
            if btn is None:
                return False
            self._press(btn)
            box = self._wait(lambda: self._search_box(hwnd), 4)
            if box is None:
                return False
        self._set_text(box, self._code)
        hit = self._wait(lambda: next((e for e in self._elements(hwnd, UIA_LINK)
                                       if self._code in (e.CachedName or "")), None), 8)
        if hit is None:
            return False
        self._press(hit)
        if self._wait(lambda: self._code in self._chat_text(hwnd), 6):
            self.log("LOOK found code %s with Gemini's chat search" % self._code)
            return True
        return False

    def _close_search(self, hwnd) -> None:
        """Close the search panel: it covers the chat, its input box and the chat list."""
        closed = 0
        for _ in range(8):
            try:
                box = self._search_box(hwnd)
                if box is None:
                    closed += 1
                    if closed == 2:  # it is missing for a moment, too, while the page is redrawn
                        return
                    time.sleep(0.3)
                    continue
                closed = 0
                close_panel(hwnd, box)
                self._wait(lambda: self._search_box(hwnd) is None, 2)
            except TRANSIENT:
                time.sleep(0.3)

    @staticmethod
    def _wait(fn, timeout: float):
        end = time.time() + timeout
        while True:
            got = fn()
            if got or time.time() > end:
                return got
            time.sleep(0.4)

    # ------------------------------------------------------------ posting

    def _post(self) -> str:
        reason = self.d.pause.check()
        if reason:
            return "skipped: control is paused"
        g = self._gemini()
        if g is None:
            return "skipped: the Gemini window is not open"
        if self._code not in self._chat_text(g.hwnd):
            return MOVED
        if self._busy(g.hwnd):
            return "input-busy"
        box = self._input_box(g.hwnd)
        if box is None:
            return "skipped: could not find Gemini's input box"
        if not self._input_empty(g.hwnd):
            return "input-busy"

        # Capture the work window, not the chat.
        self.d.back_to_work_window()
        time.sleep(0.3)
        snap = self.d.shown = self.d.snapshot(scope="screen" if self._whole else "window")
        vx, vy, vw, vh = winapi.virtual_screen()
        region = snap.region if not self._whole else (vx, vy, vx + vw, vy + vh)
        own = snap.window.hwnd if snap.window is not None and not self._whole else 0
        picture = grab(region, own, own_only=background.wanted())
        if picture is None:
            return self._tell_why(g.hwnd, "this window cannot be pictured while other windows cover it",
                                  "这个窗口被别的窗口挡住，截不了图")
        marked, hidden = in_sight(snap, self.d.work_window() or winapi.top_level(winapi.foreground())) if self._whole else (snap, 0)
        imgs = [annotate(picture, marked, region[:2]), *enlarged(picture, marked, region[:2])]
        title = snap.window.title if snap.window is not None else "the whole screen"
        what = "整个屏幕" if self._whole or snap.window is None else "窗口“%s”" % title[:40]

        msg = (
            "【自动截图 %s】%s，截图左上角在屏幕 (%d,%d)，大小 %dx%d。黄色标签 [n] 是元素编号，可用 click(target=\"[n]\")；"
            "边上的红色刻度是屏幕像素坐标，可用 click(x=..., y=...)。请看图继续任务。"
            % (time.strftime("%H:%M:%S"), what, region[0], region[1], region[2] - region[0], region[3] - region[1])
        )
        if hidden:
            msg += "当前窗口有 %d 个控件被别的窗口挡住，图上没有标；要看这个窗口本身，用 look，不要截整个屏幕。" % hidden
        problem = self._send_pictures(g.hwnd, imgs, msg)
        if problem in (MOVED, "input-busy"):
            return problem  # try again
        if problem:
            return self._tell_why(g.hwnd, problem, "图片没能贴进对话")
        return "posted a screenshot of %s (%d labelled items)" % ("the whole screen" if self._whole else '"%s"' % title, len(snap.items))

    def _send_pictures(self, hwnd, imgs: list, msg: str) -> str:
        """Paste the picture and its enlarged parts into Gemini's box, add the text and send it, all in
        the background. Returns what went wrong, or ""."""
        def buttons():
            return len(self._elements(hwnd, UIA_BUTTON))

        if self._input_box(hwnd) is None:
            return "could not find Gemini's input box"
        sent = 0
        for img in imgs:
            picture, before = _dib(img), buttons()
            box = self._input_box(hwnd)
            if box is None:
                break
            click_in(hwnd, box)
            with clipboard.borrowed([(clipboard.PICTURE, picture)]):
                background.post_combo(hwnd, [0x11, 0x56])  # Ctrl+V
                there = self._wait(lambda: buttons() > before, 6)  # it shows up above the box with buttons of its own
                if not there and not sent:
                    self.log("LOOK: Gemini did not take the picture in the background; trying it in front")
                    self._paste_in_front(hwnd)
                    there = self._wait(lambda: buttons() > before, 8)
                mine = clipboard.still_borrowed()
            if not mine:  # the person copied something at that very moment: was that pasted instead?
                self._clear_box(hwnd)
                return "input-busy"
            if not there:
                break
            sent += 1
        if not sent:
            return "Gemini did not take the picture"
        if sent < len(imgs):
            self.log("LOOK: only %d of %d pictures arrived" % (sent, len(imgs)))
        if sent > 1:
            msg += "第 1 张是完整画面，后面 %d 张是同一画面的局部放大（从左到右，从上到下），用来看清小字；坐标都按红色刻度读。" % (sent - 1)
        return self._send(hwnd, msg)

    def _tell_why(self, hwnd, problem: str, why: str) -> str:
        """The picture cannot be had. Gemini waits for it, so say so in its chat."""
        if self._code not in self._chat_text(hwnd):
            return MOVED
        self._clear_box(hwnd)
        failed = self._send(hwnd, "【自动截图 %s】没有成功：%s。不用再等，请用 observe 读取屏幕上的文字，继续完成任务。" % (
            time.strftime("%H:%M:%S"), why))
        return "skipped: " + problem if failed else "told Gemini that " + problem

    def _send(self, hwnd, msg: str) -> str:
        """Add the text to what is in Gemini's box and send it, if the chat is still the one with
        the code. Returns what went wrong, or ""."""
        box = self._input_box(hwnd)
        if box is None:
            return "could not find Gemini's input box"
        self._set_text(box, msg)

        def button():
            return next((e for e in self._elements(hwnd, UIA_BUTTON)
                         if (e.CachedName or "").strip() == SEND_BUTTON and raw(e).CurrentIsEnabled), None)

        time.sleep(0.4)
        for _ in range(3):
            send = self._wait(button, 30)  # it works once the picture is uploaded
            if send is None:
                break
            if self._code not in self._chat_text(hwnd):
                if self._box_text(hwnd) == _squeeze(msg):
                    self._clear_box(hwnd)
                return MOVED
            self._press(send)
            # Not again right away: a moment later the same button means "stop answering".
            if self._wait(lambda: self._input_empty(hwnd), 6):
                return ""
        return "" if self._input_empty(hwnd) else "Gemini did not send the picture; it is still in the input box"

    def _paste_in_front(self, hwnd) -> None:
        prev, self.d.unseen.borrowed = winapi.foreground(), True
        try:
            box = self._input_box(hwnd)
            if box is None or not winapi.focus_window(hwnd):
                return
            raw(box).SetFocus()
            time.sleep(0.15)
            if winapi.top_level(winapi.foreground()) == hwnd:  # else another window took the focus
                winapi.press_combo("ctrl+v")
                winapi.release_modifiers()
                time.sleep(0.3)
        finally:
            self.d.unseen.borrowed = False
            if prev and prev != hwnd:
                winapi.focus_window(prev)

    def _clear_box(self, hwnd) -> None:
        """Take everything out of Gemini's input box again."""
        for _ in range(10):
            b = next((e for e in self._elements(hwnd, UIA_BUTTON) if (e.CachedName or "").strip() == REMOVE), None)
            if b is None:
                break
            self._press(b)
            time.sleep(0.4)
        box = self._input_box(hwnd)
        if box is not None:
            self._set_text(box, "")

    def _box_text(self, hwnd) -> str:
        box = self._input_box(hwnd)
        return _squeeze(raw(box).GetCurrentPropertyValue(UIA_VALUE_NOW)) if box is not None else ""

    def _input_box(self, hwnd):
        edits = self._elements(hwnd, UIA_EDIT)
        for e in edits:
            if e.CachedName == INPUT_NAME:
                return e
        for e in edits:  # in case the box is renamed: Gemini's editor is a Quill editor
            if "ql-editor" in _class_of(e):
                return e
        return None

    def _input_empty(self, hwnd) -> bool:
        # Gemini's editor (Quill) has the class "ql-blank" exactly while it is empty,
        # in normal chats and in task mode alike. The placeholder text differs by
        # mode, so it is only the fallback.
        box = self._input_box(hwnd)
        cls = _class_of(box).split() if box is not None else []
        if "ql-editor" in cls:
            return "ql-blank" in cls
        return any(e.CachedName in PLACEHOLDERS for e in self._elements(hwnd, UIA_TEXT))


def _class_of(e) -> str:
    """The element's class name, read live (the shared cache does not hold it)."""
    try:
        return e.CurrentClassName or ""
    except Exception:  # noqa: BLE001
        return ""


# ---------------------------------------------------------------- picture

def _font(size: int):
    for name in ("msyh.ttc", "arial.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            pass
    return ImageFont.load_default()


def annotate(img: Image.Image, snap, origin: tuple[int, int]) -> Image.Image:
    """Draw item numbers of the snapshot on the screenshot, with screen-pixel
    rulers in a white margin above and to the left of it."""
    w, h = img.size
    mx, my = 40, 18  # margin for the rulers
    out = Image.new("RGB", (w + mx, h + my), "white")
    out.paste(img.convert("RGB"), (mx, my))
    d = ImageDraw.Draw(out)
    ox, oy = origin
    small = _font(12)
    for sx in range(-(-ox // 100) * 100, ox + w, 100):  # round screen coordinates
        x = mx + sx - ox
        d.line([(x, my - 6), (x, my + 5)], fill=(255, 0, 0), width=1)
        d.text((x + 2, 1), str(sx), fill=(220, 0, 0), font=small)
    for sy in range(-(-oy // 100) * 100, oy + h, 100):
        y = my + sy - oy
        d.line([(mx - 6, y), (mx + 5, y)], fill=(255, 0, 0), width=1)
        d.text((2, y + 1), str(sy), fill=(220, 0, 0), font=small)
    # item tags (controls only; plain text can be clicked by its words)
    tag = _font(12)
    for it in snap.items:
        if it.kind != "ui":
            continue
        l, t, r, b = it.rect
        l, t, r, b = l - ox + mx, t - oy + my, r - ox + mx, b - oy + my
        d.rectangle([l, t, r, b], outline=(255, 190, 0), width=1)
        label = str(it.id)
        tw = d.textlength(label, font=tag)
        d.rectangle([l, t, l + tw + 4, t + 14], fill=(255, 215, 0))
        d.text((l + 2, t), label, fill=(0, 0, 0), font=tag)
    return out


def in_sight(snap, hwnd: int):
    """The snapshot for a picture of the whole screen: without the controls of this window that lie
    under another program's window. Also how many those are."""
    pid, own = winapi.window_pid(hwnd), {hwnd, *winapi.popups(hwnd)}

    def seen(i) -> bool:
        h = winapi.top_level(winapi.window_at(*i.center))
        return h in own or winapi.window_pid(h) == pid

    items = [i for i in snap.items if i.kind != "ui" or seen(i)]
    return replace(snap, items=items), len(snap.items) - len(items)


def enlarged(img: Image.Image, snap, origin: tuple[int, int]) -> list[Image.Image]:
    """Parts of a large picture, enlarged and with rulers of their own. Gemini shrinks what it gets: with
    the whole screen alone it misread 13 of 60 small words, with the two halves as well none."""
    (w, h), (ox, oy), edge = img.size, origin, 40
    across, down = min(3, -(-w // 1000)), min(2, -(-h // 1200))
    if across * down == 1:
        return []
    out = []
    for y in range(down):
        for x in range(across):
            l, t = max(0, w * x // across - edge), max(0, h * y // down - edge)
            r, b = min(w, w * (x + 1) // across + edge), min(h, h * (y + 1) // down + edge)
            items = [replace(i, rect=(max(i.rect[0], ox + l), max(i.rect[1], oy + t), min(i.rect[2], ox + r), min(i.rect[3], oy + b)))
                     for i in snap.items if l <= i.center[0] - ox < r and t <= i.center[1] - oy < b]
            part = annotate(img.crop((l, t, r, b)), replace(snap, items=items), (ox + l, oy + t))
            scale = min(1.5, 2000 / max(part.size))
            out.append(part.resize((int(part.width * scale), int(part.height * scale)), Image.LANCZOS))
    return out


def _dib(img: Image.Image) -> bytes:
    """The picture as the clipboard holds it."""
    buf = io.BytesIO()
    img.save(buf, "BMP")
    return buf.getvalue()[14:]  # without the BMP file header
