"""Desktop controller: observation, target lookup and actions.

Everything that touches the screen runs on one worker thread, so actions
never overlap and UI Automation (COM) stays on the thread that created it.
"""

from __future__ import annotations

import asyncio
import difflib
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import comtypes

from . import apps, winapi
from .observe import OCR, UIA, Item, Snapshot, _norm, describe, grab, merge, reading_order


# Apps with a control whose UI Automation children never end; they are read one element at a time.
LOOPING_APPS = {"mspaint.exe"}


class ActionError(Exception):
    """An action could not be done; the message is shown to the model."""


class Desktop:
    def __init__(self, blocked_exes: set[str], log=print, ocr_scale: float = 1.5):
        self.blocked = {e.lower() for e in blocked_exes}
        self.log = log
        self.ocr_scale = ocr_scale
        self.last: Snapshot | None = None
        self.work_hwnd = 0  # last window the model worked in (not the chat app)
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
        if m and self.last is not None:
            i = int(m.group(1)) - 1
            if 0 <= i < len(self.last.windows):
                hwnd = self.last.windows[i].hwnd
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

    def remember_work_window(self) -> None:
        fg = winapi.foreground()
        if fg and not self._is_blocked(fg) and winapi.window_info(fg).title != winapi.APPROVAL_TITLE:
            self.work_hwnd = winapi.top_level(fg)

    def back_to_work_window(self) -> str:
        if not self._is_blocked(winapi.foreground()):
            return ""
        h = self.work_hwnd
        if h and winapi.user32.IsWindow(h) and winapi.user32.IsWindowVisible(h) and winapi.focus_window(h):
            time.sleep(0.2)
            return "(The chat app had the focus, so I switched back to \"%s\" first.) " % winapi.window_info(h).title
        return ""

    # ------------------------------------------------------------ observation

    def snapshot(self, window: str = "", scope: str = "window", use_ocr: bool = True) -> Snapshot:
        wins = winapi.list_windows()
        notes: list[str] = []
        target: winapi.WindowInfo | None = None
        if window:
            target = self.find_window(window)
            if target.exe.lower() not in self.blocked:
                self._focus(target)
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
        vx, vy, vw, vh = winapi.virtual_screen()
        screen = (vx, vy, vx + vw, vy + vh)
        if target is not None and not target.minimized and scope != "screen":
            l, t, r, b = target.rect
            region = (max(l, screen[0]), max(t, screen[1]), min(r, screen[2]), min(b, screen[3]))
            if region[2] - region[0] < 10 or region[3] - region[1] < 10:
                region = screen
        else:
            region = screen
        ui: list[Item] = []
        if target is not None and not target.minimized:
            try:
                if winapi.app_frozen(target.pid):
                    notes.append("This app is NOT RESPONDING (frozen), so only OCR text is listed. Give it a few "
                                 "seconds; if it stays frozen, tell the person.")
                elif target.pid in self._unreadable:
                    notes.append("This app's controls can't be read, so only OCR text is listed. Use look to see the rest.")
                else:
                    self._reading = target.pid
                    ui = self.uia.elements(target.hwnd, region, careful=target.exe.lower() in LOOPING_APPS)
                    self._reading = 0
            except Exception as ex:  # noqa: BLE001
                self._reading = 0
                notes.append("UI Automation failed for this window (%s); only OCR text is listed." % type(ex).__name__)
        text: list[Item] = []
        if use_ocr:
            try:
                cover_hwnd = target.hwnd if target is not None and region != screen else 0
                text = self.ocr.read(grab(region, cover_hwnd), region[:2])
            except Exception as ex:  # noqa: BLE001
                notes.append("OCR failed (%s)." % ex)
        items = reading_order(merge(ui, text))
        for i, it in enumerate(items, 1):
            it.id = i
        if target is not None and target.exe.lower() in self.blocked:
            notes.append("This is the chat app you are running in. You may read it, but clicks and typing here are refused. "
                         "Open or focus another window first (observe with window=..., or open_app).")
        snap = Snapshot(time.time(), None if scope == "screen" else target, region, items, wins, notes)
        self.last = snap
        self.remember_work_window()
        return snap

    def observe_text(self, window: str = "", scope: str = "window", max_items: int = 150, wait: float = 0.0) -> str:
        if wait > 0:
            time.sleep(min(wait, 30))
        snap = self.snapshot(window, scope)
        return describe(snap, max_items, self.blocked)

    # ------------------------------------------------------------ targets

    def resolve(self, target: str, x: int | None, y: int | None) -> tuple[int, int, str]:
        """Turn '[12]', a piece of visible text, or x/y into a screen point."""
        if target:
            t = target.strip()
            m = re.fullmatch(r"[\[#]?\s*(\d+)\s*\]?", t)
            if m:
                if self.last is None:
                    raise ActionError("Call observe first; there is no numbered list yet.")
                n = int(m.group(1))
                for it in self.last.items:
                    if it.id == n:
                        cx, cy = it.center
                        return cx, cy, "[%d] %s \"%s\"" % (n, it.role if it.kind == "ui" else "text", it.name)
                raise ActionError("There is no item [%d] in the last observation. Call observe again." % n)
            return self._find_text(t)
        if x is None or y is None:
            raise ActionError("Give a target (an item number like [12] or visible text) or both x and y.")
        return int(x), int(y), "point (%d,%d)" % (x, y)

    def _find_text(self, query: str) -> tuple[int, int, str]:
        snap = self.snapshot()
        q = _norm(query)
        if not q:
            raise ActionError("Empty text target.")
        best: list[tuple[int, Item, tuple[int, int]]] = []
        for it in snap.items:
            n = _norm(it.name)
            if not n:
                continue
            score = 0
            point = it.center
            if n == q:
                score = 100
            elif it.kind == "ui" and n.startswith(q):
                score = 80
            elif q in n:
                score = 70
                if it.kind == "text":
                    point = _sub_point(it, q) or point
            if score:
                if it.kind == "ui":
                    score += 5
                best.append((score, it, point))
        if not best:
            # tolerate small OCR mistakes
            for it in snap.items:
                n = _norm(it.name)
                if not n:
                    continue
                r = difflib.SequenceMatcher(None, q, n).ratio()
                if r >= 0.75:
                    best.append((int(r * 60), it, it.center))
        if not best:
            raise ActionError(
                "No text \"%s\" is visible in the active window. Call observe to see what is there, "
                "or use an item number or x/y." % query
            )
        best.sort(key=lambda b: (-b[0], b[1].rect[1], b[1].rect[0]))
        score, it, (px, py) = best[0]
        desc = "%s \"%s\"" % (it.role if it.kind == "ui" else "text", it.name)
        if len(best) > 1 and best[1][0] == score:
            desc += " (first of %d matches)" % sum(1 for b in best if b[0] == score)
        return px, py, desc

    # ------------------------------------------------------------ safety checks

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
        px, py, desc = self.resolve(target, x, y)
        self._check_point(px, py)
        winapi.click(px, py, button, clicks)
        time.sleep(0.05)
        self.remember_work_window()
        kind = {1: "Clicked", 2: "Double-clicked", 3: "Triple-clicked"}.get(clicks, "Clicked")
        if button != "left":
            kind = "%s-clicked" % button.capitalize()
        return moved + "%s %s at (%d,%d)." % (kind, desc, px, py)

    def type_text(self, text: str, target="", press_enter=False, replace=False, method="type") -> str:
        self.guard()
        msg = ""
        if not target:
            msg = self.back_to_work_window()
        if target:
            px, py, desc = self.resolve(target, None, None)
            self._check_point(px, py)
            winapi.click(px, py)
            time.sleep(0.25)
            msg = "Clicked %s at (%d,%d). " % (desc, px, py)
        self._check_keyboard_target()
        if self.uia.focused_is_password():
            raise ActionError(
                msg + "The focused field is a password field. Do not type passwords: ask the person to type it themselves."
            )
        fg = winapi.foreground()
        if replace:
            winapi.press_combo("ctrl+a")
            time.sleep(0.05)
        if method == "paste":
            winapi.paste_text(text)
        else:
            # Type in small pieces and stop if another window takes the focus,
            # so the rest of the text never lands somewhere unintended.
            done = 0
            for k in range(0, len(text), 12):
                if winapi.foreground() != fg:
                    winapi.release_modifiers()
                    title = winapi.window_info(winapi.foreground()).title if winapi.foreground() else ""
                    raise ActionError(
                        msg + "Stopped after %d of %d characters: the focus moved to another window (\"%s\"). "
                        "Check the screen before typing again." % (done, len(text), title)
                    )
                piece = text[k:k + 12]
                winapi.type_unicode(piece)
                done += len(piece)
                time.sleep(0.02)
        if press_enter:
            time.sleep(0.05)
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
        moved = self.back_to_work_window()
        self._check_keyboard_target()
        times = max(1, min(int(times), 50))
        for _ in range(times):
            for c in combos:
                self._check_keyboard_target()
                winapi.press_combo(c)
                time.sleep(0.06)
        winapi.release_modifiers()
        self.remember_work_window()
        return moved + "Pressed %s%s." % (" then ".join(combos), " x%d" % times if times > 1 else "")

    # ------------------------------------------------------------ several steps in one call

    MAX_STEPS = 25
    _VERBS = ("click", "double_click", "right_click", "type", "type_enter", "paste", "keys", "scroll", "wait")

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
        time.sleep(max(0.0, min(secs, 10.0)))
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
        if verb in ("click", "double_click", "right_click"):
            return 0.6
        if verb == "wait":
            return 0.1
        return 0.3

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
        lines: list[str] = []
        baseline = 0
        for i, ((verb, arg), raw) in enumerate(zip(parsed, steps), 1):
            before = {w.hwnd for w in winapi.list_windows()}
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
                time.sleep(0.3)
                continue
            # Watch for a while for a window or dialog the step may open. Dialogs can take
            # over a second to appear (e.g. Save As after ctrl+shift+s), so steps that tend
            # to open one are watched longer; plain typing and clicks only briefly.
            reason, fg = "", 0
            deadline = time.time() + self._settle_time(verb, arg)
            while True:
                time.sleep(0.1)
                fg = winapi.top_level(winapi.foreground())
                fresh = [w for w in winapi.list_windows()
                         if w.hwnd not in before and w.title and w.exe.lower() not in self.blocked]
                if fresh:
                    reason = "a new window appeared: \"%s\" [%s]" % (fresh[0].title[:60], fresh[0].exe)
                elif baseline and fg and fg != baseline and not self._is_blocked(fg):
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
        self.back_to_work_window()
        if target or (x is not None and y is not None):
            px, py, desc = self.resolve(target, x, y)
        else:
            fg = winapi.foreground()
            l, t, r, b = winapi.window_rect(fg) if fg else (0, 0, *winapi.primary_size())
            px, py, desc = (l + r) // 2, (t + b) // 2, "the middle of the active window"
        self._check_point(px, py)
        winapi.scroll(px, py, direction, amount)
        return "Scrolled %s by %d at %s (%d,%d)." % (direction, amount, desc, px, py)

    def drag(self, from_target="", to_target="", x1=None, y1=None, x2=None, y2=None) -> str:
        self.guard()
        self.back_to_work_window()
        ax, ay, adesc = self.resolve(from_target, x1, y1)
        bx, by, bdesc = self.resolve(to_target, x2, y2)
        self._check_point(ax, ay)
        self._check_point(bx, by)
        winapi.drag(ax, ay, bx, by)
        at = lambda desc, x, y: desc if desc.startswith("point") else "%s (%d,%d)" % (desc, x, y)
        return "Dragged from %s to %s." % (at(adesc, ax, ay), at(bdesc, bx, by))

    def open_app(self, name: str) -> str:
        self.guard()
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
        try:
            winapi.focus_window(new.hwnd)
        except Exception:
            pass
        self.remember_work_window()
        return "%s; window \"%s\" is now open." % (what.capitalize(), new.title)

    def focus(self, window: str) -> str:
        self.guard()
        w = self.find_window(window)
        self._focus(w)
        if w.exe.lower() not in self.blocked:
            self.work_hwnd = w.hwnd
        return "Brought \"%s\" to the front." % w.title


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
