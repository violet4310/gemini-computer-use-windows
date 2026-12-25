"""Stands for a person who goes on working while a task runs: a full-screen window in front of
everything. It counts how often and how long it was not the active window or did not get the
keyboard, and whether the mouse moved."""

from __future__ import annotations

import subprocess
import sys
import threading
import time

from gcu import winapi

TITLE = "GCU Bench person"
WINDOW = """
import ctypes, tkinter
ctypes.windll.shcore.SetProcessDpiAwareness(2)
r = tkinter.Tk(); r.title(%r); r.state("zoomed"); r.configure(bg="#335")
tkinter.Label(r, text="Gemini 正在后台做测试任务，做完自动关闭", fg="white", bg="#335", font=("", 24)).pack(expand=True)
r.after(200, r.focus_force); r.mainloop()
""" % TITLE


class Person:
    def __init__(self):
        self._window = subprocess.Popen([sys.executable, "-c", WINDOW])
        end = time.time() + 15
        self.hwnd = 0
        while not self.hwnd and time.time() < end:
            time.sleep(0.2)
            self.hwnd = next((w.hwnd for w in winapi.list_windows() if w.title == TITLE), 0)
        if not self.hwnd:
            raise RuntimeError("the test window did not open")
        time.sleep(0.5)
        winapi.focus_window(self.hwnd)
        self._on, self._seen = True, self._nothing()
        threading.Thread(target=self._watch, daemon=True).start()

    @staticmethod
    def _nothing() -> dict:
        return {"times": 0, "seconds": 0.0, "longest": 0.0, "by": {}, "mouse": 0}

    def _watch(self) -> None:
        self._away, last, pos = 0.0, time.time(), winapi.cursor_pos()
        while self._on:
            time.sleep(0.005)
            now, front, seen = time.time(), winapi.top_level(winapi.foreground()), self._seen
            if front != self.hwnd or winapi.takes_no_keys(front):
                if not self._away:
                    seen["times"] += 1
                    name = "no keyboard" if front == self.hwnd else winapi.window_info(front).exe if front else "no window"
                    seen["by"][name] = seen["by"].get(name, 0) + 1
                self._away += now - last
                seen["seconds"] += now - last
                seen["longest"] = max(seen["longest"], self._away)
            else:
                self._away = 0.0
            if winapi.cursor_pos() != pos:
                pos = winapi.cursor_pos()
                seen["mouse"] += 1
            last = now

    def take(self) -> dict:
        """What happened since the last call. Then the person's window is the active one again."""
        seen, self._seen = self._seen, self._nothing()
        if winapi.top_level(winapi.foreground()) != self.hwnd:
            winapi.focus_window(self.hwnd)
        self._away = 0.0
        return {k: round(v, 2) if isinstance(v, float) else v for k, v in seen.items()}

    def close(self) -> None:
        self._on = False
        self._window.terminate()
