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
    gsa --new --cleanup "question"    delete the chat once the reply is read
    gsa --delete-chat "标题"           delete a chat by its sidebar title
    gsa --modes                       list the models in the mode menu
    type q.txt | gsa --new -          read the question from stdin

The reply is also saved under state/ask/. The Gemini window comes to the front
for about a second while the question is pasted; the previous window is then
brought back.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from _ctypes import COMError

from . import winapi
from .observe import UIA, Snap, raw

BUSY_BUTTON = "停止回答"
INPUT_NAME = "为 Gemini 输入提示"
NEW_CHAT = "发起新对话"
MODE_BUTTON = "打开模式选择器"
REPLY_CLASS = "markdown-main-panel"
UIA_BUTTON, UIA_EDIT, UIA_LINK, UIA_TEXT, UIA_MENUITEM, UIA_RADIO = 50000, 50004, 50005, 50020, 50011, 50013
P_NAME, P_TYPE, P_RECT, P_CLASS = 30005, 30003, 30001, 30012
INVOKE, TEXT_PATTERN, SCROLL_ITEM = 10000, 10014, 10017
SNAP_PROPS = ("CachedName", "CachedControlType", "CachedClassName", "CachedBoundingRectangle")
BREAK_TEXT = "你已经与 Gemini 聊了好一会儿"  # Gemini's "休息一下" (take a break) reminder
BREAK_BUTTON = "知道了"
CHAT_LIST = "近期对话"
MAX_FILE_CHARS = 400_000


class AskError(Exception):
    pass


class Gemini:
    def __init__(self):
        self.u = UIA()
        cr = self.u.iuia.CreateCacheRequest()
        for p in (P_NAME, P_TYPE, P_RECT, P_CLASS):
            cr.AddProperty(p)
        self.cache = cr
        self.win = self._window()

    # ------------------------------------------------------------ UI tree

    def _window(self):
        for w in winapi.list_windows():
            if w.exe.lower() == "gemini.exe":
                if w.minimized:
                    winapi.user32.ShowWindow(w.hwnd, 4)  # SW_SHOWNOACTIVATE
                    time.sleep(0.8)
                return winapi.window_info(w.hwnd)
        raise AskError("The Gemini app is not open.")

    def _all(self, cond=None, under=None):
        # Gemini's (Electron) window briefly fails UI Automation reads while it
        # redraws (COMError 0x80040201), so a failed read is retried a few times.
        cond = cond or self.u.iuia.CreateTrueCondition()
        for attempt in range(5):
            try:
                root = raw(under) if under is not None else self.u.iuia.ElementFromHandle(self.win.hwnd)
                arr = root.FindAllBuildCache(4, cond, self.cache)
                return [Snap(arr.GetElement(i), SNAP_PROPS) for i in range(arr.Length)]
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
            docs = [d for d in self._all(self.u.iuia.CreatePropertyCondition(P_TYPE, 50030))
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

    def _esc(self) -> None:
        """Press Escape, but only while Gemini is the front window: an Escape that
        lands in another app (a chat agent's window, say) can cancel its work."""
        if winapi.top_level(winapi.foreground()) == self.win.hwnd:
            winapi.press_combo("escape")

    def _invoke(self, e) -> None:
        e.GetCurrentPattern(INVOKE).QueryInterface(self.u.mod.IUIAutomationInvokePattern).Invoke()

    def close_search(self) -> bool:
        """Close the chat-search panel, which covers the chat list and the new-chat link."""
        if not any(e.CachedName == "搜索对话内容" for e in self._by_type(UIA_EDIT)):
            return False
        prev = winapi.foreground()
        winapi.focus_window(self.win.hwnd)
        time.sleep(0.3)
        self._esc()
        time.sleep(1.0)
        if prev and prev != self.win.hwnd:
            winapi.focus_window(prev)
        return True

    def dismiss_break(self) -> bool:
        """Gemini sometimes covers the whole window with a "休息一下" (take a break)
        reminder after long use; nothing else can be read or clicked until it is closed."""
        texts = self._by_type(UIA_TEXT)
        if not any(BREAK_TEXT in (t.CachedName or "") for t in texts):
            return False
        for b in self._by_type(UIA_BUTTON):
            if b.CachedName == BREAK_BUTTON:
                self._invoke(b)
                print("[closed Gemini's 休息一下 reminder]", file=sys.stderr)
                time.sleep(1.5)
                return True
        return False

    def _names_at(self, x: int, y: int) -> list[str]:
        """Names of the element at a screen point and of a few of its parents."""
        names = []
        try:
            e = self.u.iuia.ElementFromPoint(self.u.mod.tagPOINT(x, y))
            walker = self.u.iuia.ControlViewWalker
            for _ in range(4):
                if not e:
                    break
                names.append(e.CurrentName or "")
                e = walker.GetParentElement(e)
        except Exception:  # noqa: BLE001
            pass
        return names

    def _all_chat_titles(self) -> list[str]:
        groups = self._all(self.u.iuia.CreatePropertyCondition(P_NAME, CHAT_LIST))
        if not groups:
            return []
        return [e.CachedName for e in self._all(self.u.iuia.CreatePropertyCondition(P_TYPE, UIA_LINK), under=groups[0])]

    def _click(self, e) -> None:
        r = e.CachedBoundingRectangle
        winapi.click((r.left + r.right) // 2, (r.top + r.bottom) // 2)

    # ------------------------------------------------------------ actions

    def new_chat(self, wait: float = 120) -> None:
        # While a reply or task is still running (in another chat, say) Gemini may show
        # a layout without the new-chat link, so wait for it instead of giving up.
        start = time.time()
        while True:
            self.dismiss_break()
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
        for _ in range(20):
            time.sleep(0.5)
            if not self.replies() and self.input_box() is not None:
                return
        raise AskError("The new chat did not open.")

    def _mode_button(self):
        for e in self._by_type(UIA_BUTTON):
            if (e.CachedName or "").startswith(MODE_BUTTON):
                return e
        raise AskError("Could not find the mode (model) menu.")

    def modes(self) -> list[str]:
        """Open the mode menu, list its entries, close it."""
        btn = self._mode_button()
        winapi.focus_window(self.win.hwnd)
        self._click(btn)
        time.sleep(1.0)
        items = [e.CachedName for e in self._by_type(UIA_RADIO) + self._by_type(UIA_MENUITEM) if e.CachedName]
        self._esc()
        return items

    def pick_mode(self, name: str) -> str:
        btn = self._mode_button()
        if name.lower() in (btn.CachedName or "").lower():
            return btn.CachedName
        winapi.focus_window(self.win.hwnd)
        self._click(btn)
        time.sleep(1.0)
        for e in self._by_type(UIA_RADIO):
            n = (e.CachedName or "").replace("已选中 ", "")
            if name.lower() in n.lower():
                self._click(e)
                time.sleep(0.8)
                if self._by_type(UIA_RADIO):  # menu still open
                    self._esc()
                return n
        self._esc()
        raise AskError("No mode matching %r in the menu." % name)

    def _wait_for(self, match, timeout: float = 10) -> list:
        """Elements for which match(e) holds; waits for them, as the page may still be drawing."""
        end = time.time() + timeout
        while True:
            found = [e for e in self._all() if match(e)]
            if found or time.time() > end:
                return found
            time.sleep(0.5)

    def task_mode(self, folder: str) -> str:
        """In a new chat: switch to 任务 (task) mode and pick one of the connected folders."""
        seg = self._wait_for(lambda e: (e.CachedName or "").strip() == "任务"
                             and "segmented" in (e.CachedClassName or ""))
        if not seg:
            raise AskError("Task mode is not offered here (start a new chat with --new).")
        winapi.focus_window(self.win.hwnd)
        time.sleep(0.3)
        self._click(seg[0])
        time.sleep(1.0)
        chip = self._wait_for(lambda e: "folder-chip" in (e.CachedClassName or ""))
        if not chip:
            raise AskError("Could not find the folder button of task mode.")
        self._click(chip[0])
        time.sleep(1.0)
        items = self._wait_for(lambda e: "folder-menu-item" in (e.CachedClassName or ""))
        names = [e.CachedName or "" for e in items]
        for e, n in zip(items, names):
            if n.split(" ")[0].lower() == folder.lower():
                self._click(e)
                time.sleep(1.0)
                return n
        for e, n in zip(items, names):
            if folder.lower() in n.lower():
                self._click(e)
                time.sleep(1.0)
                return n
        self._esc()
        raise AskError("No connected folder matches %r. Connected: %s" % (folder, "; ".join(names)))

    def current_title(self) -> str:
        for d in self._all(self.u.iuia.CreatePropertyCondition(P_TYPE, 50030)):
            n = d.CachedName or ""
            if n.endswith(" - Google Gemini"):
                return n[: -len(" - Google Gemini")]
        return ""

    def _chat_links(self, title: str):
        groups = self._all(self.u.iuia.CreatePropertyCondition(P_NAME, CHAT_LIST))
        if not groups:
            return []
        links = self._all(self.u.iuia.CreatePropertyCondition(P_TYPE, UIA_LINK), under=groups[0])
        return [e for e in links if e.CachedName == title]

    def delete_chat(self, title: str, prefer_open: bool = False) -> bool:
        """Delete one chat with this title from the sidebar (its menu → 删除 → confirm).
        Tries up to three times: right after a reply the list may still be re-sorting, and
        then an attempt stops before clicking anything."""
        start = len(self._chat_links(title))
        for attempt in range(3):
            if attempt:
                time.sleep(2)
            if self._delete_once(title, prefer_open):
                return True
            if start and len(self._chat_links(title)) < start:
                return True
        return False

    def _delete_once(self, title: str, prefer_open: bool) -> bool:
        links = self._chat_links(title)
        if not links:
            return False
        idx = 0
        if prefer_open:
            idx = next((i for i, e in enumerate(links)
                        if any(k in (e.CachedClassName or "") for k in ("selected", "active"))), 0)
        link = links[idx]
        try:
            link.GetCurrentPattern(SCROLL_ITEM).QueryInterface(self.u.mod.IUIAutomationScrollItemPattern).ScrollIntoView()
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.5)
        winapi.focus_window(self.win.hwnd)
        time.sleep(0.3)
        # Re-read the position after scrolling; same index as the chosen link.
        fresh = self._chat_links(title)
        if not fresh:
            return False
        rect = fresh[min(idx, len(fresh) - 1)].CachedBoundingRectangle
        if rect.bottom <= rect.top:
            return False
        target_y = (rect.top + rect.bottom) // 2
        winapi.move(rect.left + (rect.right - rect.left) // 3, target_y)
        time.sleep(0.6)
        menu_name = "“%s”的更多选项" % title
        btns = [e for e in self._by_type(UIA_BUTTON) if e.CachedName == menu_name]
        btns.sort(key=lambda e: abs((e.CachedBoundingRectangle.top + e.CachedBoundingRectangle.bottom) // 2 - target_y))
        if not btns:
            return False
        before_all = self._all_chat_titles()
        before = before_all.count(title)
        # The menu button only exists while hovered and cannot be invoked, so it must be
        # clicked. Right before clicking, make sure the point is still this chat's button:
        # if the list re-sorted meanwhile, a click there would open another chat's menu.
        r = btns[0].CachedBoundingRectangle
        cx, cy = (r.left + r.right) // 2, (r.top + r.bottom) // 2
        if menu_name not in self._names_at(cx, cy):
            return False
        winapi.click(cx, cy)
        time.sleep(0.8)
        items = [e for e in self._by_type(UIA_MENUITEM) if "删除" in (e.CachedName or "")]
        if not items:
            self._esc()
            return False
        try:
            self._invoke(items[0])
        except Exception:  # noqa: BLE001
            self._click(items[0])
        time.sleep(1.0)
        confirm = [e for e in self._by_type(UIA_BUTTON) if (e.CachedName or "").strip() == "删除"]
        if not confirm:
            self._esc()
            return False
        self._click(confirm[-1])
        for _ in range(10):
            time.sleep(0.5)
            after_all = self._all_chat_titles()
            if after_all.count(title) < before:
                lost = [t for t in set(before_all) if t != title and after_all.count(t) < before_all.count(t)]
                if lost:
                    print("WARNING: other chats also left the list: %s" % ", ".join(lost), file=sys.stderr)
                return True
        return False

    def send(self, text: str) -> None:
        box = self.input_box()
        if box is None:
            raise AskError("Could not find Gemini's input box.")
        if self.busy():
            raise AskError("Gemini is still answering in this chat.")
        before = winapi.foreground()
        old = _get_clip_text()
        try:
            if not winapi.focus_window(self.win.hwnd):
                raise AskError("Could not bring Gemini to the front.")
            time.sleep(0.3)
            self._click(self.input_box())
            time.sleep(0.2)
            winapi._set_clip(text)
            winapi.press_combo("ctrl+v")
            time.sleep(0.8 + min(len(text) / 20000, 4))
            winapi.press_combo("enter")
            winapi.release_modifiers()
            time.sleep(0.5)
        finally:
            if old is not None:
                try:
                    winapi._set_clip(old)
                except Exception:  # noqa: BLE001
                    pass
            if before and before != self.win.hwnd:
                winapi.focus_window(before)

    def nudge(self) -> None:
        """In the background Gemini sometimes stops updating its page (most often while
        another window covers it completely): the answer is ready but never shows.
        Raising the window is not enough; focusing it usually is, and input always was.
        So: focus it, move the mouse over the chat for a moment, then give the mouse and
        the focus back."""
        prev, cursor = winapi.foreground(), winapi.cursor_pos()
        winapi.focus_window(self.win.hwnd)
        time.sleep(0.3)
        left, top, right, bottom = winapi.window_rect(self.win.hwnd)
        for k in range(6):
            winapi.move(left + (right - left) * 3 // 5 + 15 * k, top + (bottom - top) // 2 + 10 * k)
            time.sleep(0.15)
        time.sleep(0.8)
        winapi.move(*cursor)
        if prev and prev != self.win.hwnd:
            winapi.focus_window(prev)

    def wait_reply(self, n_before: int, timeout: float) -> str:
        # Done = a new reply with real text, no "停止回答" button, and the text unchanged
        # for a while. (While a model is still thinking the reply is empty and some
        # modes show no stop button, so "no stop button" alone is not enough.)
        start = time.time()
        last_text, same_since = None, None
        changed_at, nudged_at = start, 0.0
        limit = timeout if timeout > 0 else float("inf")  # 0 = no limit
        while time.time() - start < limit:
            time.sleep(2)
            try:
                self.dismiss_break()
                reps = self.replies()
                busy = self.busy()
                text = self.reply_text(reps[-1]) if len(reps) > n_before else ""
            except Exception:  # noqa: BLE001  (the page changed while it was read)
                last_text, same_since = None, None
                continue
            if len(reps) <= n_before and not busy and time.time() - start > 300:
                raise AskError("Gemini did not start answering (was the question sent?).")
            real = text.replace("\ufffc", "").strip()
            now = time.time()
            if text != last_text:
                changed_at = now
            elif ((busy or not real) and now - changed_at >= 15 and now - nudged_at >= 45
                  and winapi.top_level(winapi.foreground()) != self.win.hwnd
                  and not _tool_call_running() and winapi.idle_seconds() >= 10):
                # No tool call running and no input for 10 s: neither Gemini's own work
                # nor someone typing at the PC is interrupted.
                print("[Gemini seemed stuck in the background: brought it up for a moment]", file=sys.stderr)
                self.nudge()
                nudged_at = time.time()
            if busy or not real or text != last_text:
                last_text, same_since = text, time.time()
                continue
            if time.time() - same_since >= 8:
                return text
        raise AskError("No complete reply after %d s. Gemini may still be working: the chat stays open "
                       "in the Gemini window." % timeout)


ACTIONS_LOG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "state", "actions.log")


def _tool_call_running() -> bool:
    """True when the computer-use server has started a tool call that has not finished:
    the last line of its log is the call itself, not its result."""
    try:
        with open(ACTIONS_LOG, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 4000))
            lines = [ln for ln in f.read().decode("utf-8", "replace").splitlines() if ln.strip()]
    except OSError:
        return False
    if not (lines and " CALL " in lines[-1]):
        return False
    try:  # an observe call from an older server version logged no result line
        started = time.mktime(time.strptime(lines[-1][:19], "%Y-%m-%d %H:%M:%S"))
    except ValueError:
        return True
    return time.time() - started < 90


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


def _get_clip_text():
    try:
        import win32clipboard as cb

        cb.OpenClipboard()
        try:
            if cb.IsClipboardFormatAvailable(13):
                return cb.GetClipboardData(13)
        finally:
            cb.CloseClipboard()
    except Exception:  # noqa: BLE001
        pass
    return None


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
    ap.add_argument("--file", action="append", default=[], help="add a text file to the question (repeatable)")
    ap.add_argument("--mode", help="pick the model whose menu entry contains this text")
    ap.add_argument("--modes", action="store_true", help="list the entries of the model menu and exit")
    ap.add_argument("--timeout", type=float, default=3600,
                    help="seconds to wait for the reply (default 3600 = 1 hour; 0 = no limit)")
    ap.add_argument("--task", metavar="FOLDER",
                    help="use 任务 (task) mode with this connected folder, e.g. Desktop (implies --new)")
    ap.add_argument("--cleanup", action="store_true", help="delete the chat after the reply is read")
    ap.add_argument("--delete-chat", action="append", default=[], metavar="TITLE",
                    help="delete a chat with this sidebar title (repeatable) and exit")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    try:
        g = Gemini()
        if args.delete_chat:
            bad = 0
            for t in args.delete_chat:
                ok = g.delete_chat(t)
                print("%s: %s" % ("deleted" if ok else "NOT deleted", t))
                bad += not ok
            return 1 if bad else 0
        if args.modes:
            print("\n".join(g.modes()))
            return 0
        if not args.prompt:
            ap.error("give a question")
        prompt = sys.stdin.read() if args.prompt == "-" else args.prompt
        if _looks_garbled(prompt):
            raise AskError(
                "The question arrived as question marks: its characters were lost before gsa got them. "
                "Windows PowerShell 5.1 pipes text to programs as ASCII; run "
                "$OutputEncoding = [System.Text.UTF8Encoding]::new($false) first, or use --file.")
        question = build_question(prompt, args.file)
        if args.new or args.task:
            g.new_chat()
        if args.task:
            print("[task folder: %s]" % g.task_mode(args.task), file=sys.stderr)
        if args.mode:
            print("[mode: %s]" % g.pick_mode(args.mode), file=sys.stderr)
        n_before = len(g.replies())
        g.send(question)
        reply = g.wait_reply(n_before, args.timeout)
        if args.cleanup:
            time.sleep(2)
            title = g.current_title()
            ok = bool(title) and g.delete_chat(title, prefer_open=True)
            print("[chat %s: %s]" % ("deleted" if ok else "NOT deleted", title), file=sys.stderr)
    except AskError as ex:
        print("ERROR: %s" % ex, file=sys.stderr)
        return 2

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
