"""Real screenshots for the model, through the Gemini chat itself.

Gemini drops pictures that a tool returns, and it cannot open image links. It
does see pictures pasted into its own chat. So `look` queues a screenshot and
gives the model a short code to put in its reply. The Gemini window on this PC
then finds the chat that holds the code (see _find_chat), waits until the
reply has ended, captures the
screen, labels it with the item numbers of a fresh observation and pixel
rulers, and pastes it into that chat as the next message. The model continues
the task in its next reply, seeing the picture.

A screenshot only ever goes into a chat that shows its code. If no chat on this
PC does, nothing is posted, and the next tool result tells the model so.

Limits: at most MAX_POSTS screenshots per 10 minutes; nothing is posted while
control is paused or while the person has unsent text in Gemini's input box.
"""

from __future__ import annotations

import io
import secrets
import threading
import time
from concurrent.futures import TimeoutError as FutureTimeout
from collections import deque

from _ctypes import COMError

from PIL import Image, ImageDraw, ImageFont

from . import winapi
from .observe import Snap, grab, raw

# UI Automation on Gemini's (Electron) window fails for a moment while it redraws:
# COMError 0x80040201. Such errors are retried instead of ending the look.
TRANSIENT = (COMError, OSError)

BUSY_BUTTON = "停止回答"  # shown by Gemini while it is answering
INPUT_NAME = "为 Gemini 输入提示"  # the chat input box
PLACEHOLDERS = ("问问 Gemini", "描述任务")  # shown while the box is empty (chat / task mode)
BREAK_TEXT = "你已经与 Gemini 聊了好一会儿"  # "休息一下" reminder that covers the window
CODE_WORD = "截图码"
MAX_POSTS = 30
SEARCH = "搜索对话内容"  # Gemini's chat search (button, then the search box)
CHAT_LIST = "近期对话"  # sidebar group that lists the chats
PINNED = "固定的对话"  # marker of a pinned chat in that list
FIND_TIMEOUT = 300  # at most this long in all (mostly waiting for a long reply to end)
UIA_BUTTON, UIA_EDIT, UIA_LINK, UIA_TEXT = 50000, 50004, 50005, 50020
UIA_NAME, UIA_TYPE, UIA_INVOKE = 30005, 30003, 10000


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

    # ------------------------------------------------------------ requests

    def request(self, whole_screen: bool = False) -> str:
        with self._lock:
            now = time.time()
            while self._recent and now - self._recent[0] > 600:
                self._recent.popleft()
            if self._pending:
                return ("A screenshot is already queued. End your reply now and include the code %s %s in it."
                        % (CODE_WORD, self._code))
            if len(self._recent) >= MAX_POSTS:
                raise LookError("Already %d screenshots in the last 10 minutes. Use observe (text) for now." % MAX_POSTS)
            self._pending = True
            self._recent.append(now)
            self._whole = whole_screen
            self._code = "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(6))
        threading.Thread(target=self._run, name="gcu-look", daemon=True).start()
        return "Screenshot of %s queued. Code: %s %s. Finish this reply with a short sentence that includes the code." % (
            "the whole screen" if whole_screen else "the active window", CODE_WORD, self._code)

    def take_notice(self) -> str:
        """A message for the model about a screenshot that could not be delivered (once)."""
        with self._lock:
            notice, self._notice = self._notice, ""
        return notice

    def _run(self) -> None:
        try:
            time.sleep(2.5)
            how = self._find_chat(timeout=FIND_TIMEOUT)
            if not how:
                self.log("LOOK gave up: no chat on this PC shows code %s (nothing was posted)" % self._code)
                with self._lock:
                    self._notice = (
                        "NOTE: the screenshot for %s %s was NOT delivered: the Gemini app on the PC could not find "
                        "this chat. Do not wait for it; use observe (text) to see the screen instead."
                        % (CODE_WORD, self._code))
                return
            for _ in range(12):
                result = self._on_worker(self._post)
                if result != "input-busy":
                    self.log("LOOK %s (%s)" % (result, how))
                    return
                time.sleep(10)
            self.log("LOOK gave up: the Gemini input box kept unsent text")
        except Exception as ex:  # noqa: BLE001
            self.log("LOOK error: %r" % ex)
        finally:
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
           listed yet) and open every listed chat once.
        Returns how the chat was found, or "" when it was not (or on timeout)."""
        start = time.time()
        ready_since = None
        next_look = start + 6  # give the reply time to end before looking elsewhere
        step = 0
        while time.time() - start < timeout:
            state = self._on_worker(self._chat_state)
            now = time.time()
            if state == "busy":
                ready_since = None
            elif state == "ready":
                ready_since = ready_since or now
                if now - ready_since >= 2.0:
                    return "chat found by its code"
            elif state == "other":
                ready_since = None
                if now >= next_look:
                    step += 1
                    if step <= 2:
                        if self._on_worker(self._scan_chats, 2) or self._on_worker(self._search_chat):
                            continue  # the code chat is open now: wait for its reply to end
                        next_look = time.time() + 15
                    elif step == 3:
                        self._on_worker(self._refresh_list, timeout=60)
                        if self._on_worker(self._scan_chats, 0, timeout=300):
                            continue
                        return ""  # looked everywhere once: give up
            time.sleep(1.0)
        return ""

    def _gemini(self):
        for w in winapi.list_windows():
            if w.exe.lower() == "gemini.exe":
                if w.minimized:
                    winapi.user32.ShowWindow(w.hwnd, 4)  # SW_SHOWNOACTIVATE
                    time.sleep(0.5)
                    w = winapi.window_info(w.hwnd)
                return w
        return None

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
            if g is None:
                return "missing"
            if self._close_break(g.hwnd):
                return "unknown"
            if self._busy(g.hwnd):
                return "busy"
            return "ready" if self._code in self._chat_text(g.hwnd) else "other"
        except TRANSIENT:
            return "unknown"  # the caller just polls again

    def _close_break(self, hwnd) -> bool:
        """Close Gemini's "休息一下" (take a break) reminder, which hides the chat."""
        if not any(BREAK_TEXT in (e.CachedName or "") for e in self._elements(hwnd, UIA_TEXT)):
            return False
        for b in self._elements(hwnd, UIA_BUTTON):
            if b.CachedName == "知道了":
                b.GetCurrentPattern(UIA_INVOKE).QueryInterface(self.d.uia.mod.IUIAutomationInvokePattern).Invoke()
                self.log("LOOK closed Gemini's 休息一下 reminder")
                time.sleep(1.5)
                return True
        return False

    def _chat_links(self, hwnd, limit: int = 0):
        """Sidebar chat links. The list shows the pinned chats, then the others, each
        part by recent activity. limit=2: the top chat of each part; 0: all of them."""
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
        if limit == 2:
            return pinned[:1] + others[:1]
        return pinned + others

    def _scan_chats(self, limit: int) -> bool:
        """Open sidebar chats one by one (see _chat_links) until one shows the code."""
        try:
            g = self._gemini()
            if g is None or self.d.pause.check():
                return False
            for e in self._chat_links(g.hwnd, limit):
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
        Gemini is idle with an empty input box, and only with Gemini in front."""
        g = self._gemini()
        if g is None or self.d.pause.check():
            return False
        try:
            if self._busy(g.hwnd) or not self._input_empty(g.hwnd):
                return False
        except TRANSIENT:
            return False
        prev = winapi.foreground()
        try:
            if not winapi.focus_window(g.hwnd):
                return False
            time.sleep(0.4)
            if winapi.top_level(winapi.foreground()) != g.hwnd:
                return False
            winapi.press_combo("ctrl+r")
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
        finally:
            if prev and prev != g.hwnd:
                winapi.focus_window(prev)

    def _click_el(self, e) -> None:
        r = e.CachedBoundingRectangle
        winapi.click((r.left + r.right) // 2, (r.top + r.bottom) // 2)

    def _search_box(self, hwnd):
        return next((e for e in self._elements(hwnd, UIA_EDIT) if e.CachedName == SEARCH), None)

    def _search_chat(self) -> bool:
        """Look for the code with Gemini's chat search and open the chat that has it.
        Returns True only when the open chat then shows the code."""
        g = self._gemini()
        if g is None or self.d.pause.check():
            return False
        prev = winapi.foreground()
        found = False
        try:
            if not winapi.focus_window(g.hwnd):
                return False
            time.sleep(0.4)
            box = self._search_box(g.hwnd)
            if box is None:
                btn = next((e for e in self._elements(g.hwnd, UIA_BUTTON) if e.CachedName == SEARCH), None)
                if btn is None:
                    return False
                self._click_el(btn)
                time.sleep(2.0)
                box = self._search_box(g.hwnd)
                if box is None:
                    return False
            # Keys only while Gemini is in front.
            if winapi.top_level(winapi.foreground()) != g.hwnd:
                return False
            self._click_el(box)
            time.sleep(0.3)
            winapi.press_combo("ctrl+a")
            winapi.paste_text(self._code)
            hit = None
            for _ in range(8):
                time.sleep(1.0)
                hit = next((e for e in self._elements(g.hwnd, UIA_LINK) if self._code in (e.CachedName or "")), None)
                if hit is not None:
                    break
            if hit is None:
                if winapi.top_level(winapi.foreground()) == g.hwnd:
                    winapi.press_combo("escape")
                    time.sleep(0.8)
                return False
            self._click_el(hit)
            for _ in range(12):
                time.sleep(0.5)
                if self._code in self._chat_text(g.hwnd):
                    self.log("LOOK found code %s with Gemini's chat search" % self._code)
                    found = True
                    return True
            return False
        except TRANSIENT:
            return False  # searched again later
        finally:
            if not found and prev and prev != g.hwnd:
                winapi.focus_window(prev)

    # ------------------------------------------------------------ posting

    def _post(self) -> str:
        reason = self.d.pause.check()
        if reason:
            return "skipped: control is paused"
        g = self._gemini()
        if g is None:
            return "skipped: the Gemini window is not open"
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
        snap = self.d.snapshot(scope="screen" if self._whole else "window")
        vx, vy, vw, vh = winapi.virtual_screen()
        region = snap.region if not self._whole else (vx, vy, vx + vw, vy + vh)
        own = snap.window.hwnd if snap.window is not None and not self._whole else 0
        img = annotate(grab(region, own), snap, region[:2])
        title = snap.window.title if snap.window is not None else "the whole screen"
        what = "整个屏幕" if self._whole or snap.window is None else "窗口“%s”" % title[:40]

        # Paste into Gemini.
        if not winapi.focus_window(g.hwnd):
            return "skipped: could not bring Gemini to the front"
        time.sleep(0.4)
        box = self._input_box(g.hwnd)
        if box is None:
            return "skipped: could not find Gemini's input box"
        r = box.CachedBoundingRectangle
        winapi.click((r.left + r.right) // 2, (r.top + r.bottom) // 2)
        time.sleep(0.25)
        old = _get_clip_text()
        _set_clip_image(img)
        winapi.press_combo("ctrl+v")
        time.sleep(2.0)
        msg = (
            "【自动截图 %s】%s，截图左上角在屏幕 (%d,%d)，大小 %dx%d。黄色标签 [n] 是元素编号，可用 click(target=\"[n]\")；"
            "边上的红色刻度是屏幕像素坐标，可用 click(x=..., y=...)。请看图继续任务。"
            % (time.strftime("%H:%M:%S"), what, region[0], region[1], region[2] - region[0], region[3] - region[1])
        )
        winapi._set_clip(msg)
        winapi.press_combo("ctrl+v")
        time.sleep(0.4)
        winapi.press_combo("enter")
        winapi.release_modifiers()
        time.sleep(0.6)
        if old is not None:
            try:
                winapi._set_clip(old)
            except Exception:  # noqa: BLE001
                pass
        return "posted a screenshot of %s (%d labelled items)" % ("the whole screen" if self._whole else '"%s"' % title, len(snap.items))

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


def _set_clip_image(img: Image.Image) -> None:
    import win32clipboard as cb

    buf = io.BytesIO()
    img.save(buf, "BMP")
    dib = buf.getvalue()[14:]  # drop the BMP file header
    for _ in range(10):
        try:
            cb.OpenClipboard()
            break
        except Exception:  # noqa: BLE001
            time.sleep(0.05)
    try:
        cb.EmptyClipboard()
        cb.SetClipboardData(cb.CF_DIB, dib)
    finally:
        cb.CloseClipboard()


def _get_clip_text() -> str | None:
    import win32clipboard as cb

    try:
        cb.OpenClipboard()
        try:
            if cb.IsClipboardFormatAvailable(13):
                return cb.GetClipboardData(13)
        finally:
            cb.CloseClipboard()
    except Exception:  # noqa: BLE001
        pass
    return None
