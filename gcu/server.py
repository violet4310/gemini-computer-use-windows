"""MCP server that gives the Gemini app computer use on Windows.

Gemini cannot see images returned by MCP tools, so the screen is given to it
as numbered text (UI Automation controls + OCR text with coordinates). The
model then clicks an item by its number or by its text, types, presses keys
and scrolls. Each action returns a fresh observation of the active window.
When text is not enough, `look` pastes a labelled screenshot into the Gemini
chat itself (see vision.py), where the model can see it.

Environment:
  GCU_PUBLIC_URL   public https base URL of the tunnel (required for OAuth)
  GCU_PORT         local port, default 8765
  GCU_NO_AUTH=1    turn OAuth off (only for local testing; never with a tunnel)
  GCU_BLOCKED      extra comma-separated .exe names the model may not operate
"""

from __future__ import annotations

import json
import os
import sys
import time
from typing import Annotated, Literal

import uvicorn
from pydantic import Field

from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from . import winapi
from .auth import SCOPE, LocalApprovalProvider
from .desktop import ActionError, Desktop
from .vision import LookError, ScreenPoster

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE = os.path.join(ROOT, "state")
os.makedirs(STATE, exist_ok=True)
LOG_PATH = os.path.join(STATE, "actions.log")
HOST = "127.0.0.1"
PORT = int(os.environ.get("GCU_PORT", "8765"))
PUBLIC_URL = os.environ.get("GCU_PUBLIC_URL", "").rstrip("/")
NO_AUTH = os.environ.get("GCU_NO_AUTH") == "1"
BLOCKED = {"gemini.exe"} | {e.strip().lower() for e in os.environ.get("GCU_BLOCKED", "").split(",") if e.strip()}


def log(msg: str) -> None:
    line = "%s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    print(line, flush=True)
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(line + "\n")


INSTRUCTIONS = """\
You control a Windows computer through these tools. The screen is described to
you as text; when that is not enough, call look to get a real screenshot.

How it works:
1. Call observe. It lists the open windows (W1, W2 ...) and the contents of the
   active window: controls from UI Automation (Button "保存", Edit "搜索" ...)
   and text read from the screen by OCR, each with a number [n] and its
   centre point @(x,y) in screen pixels.
2. Act with click / type_text / press_keys / scroll / drag / open_app. Point at
   things by number ("[12]"), by the visible text ("保存"), or by x and y.
   Numbers come from the latest observation only.
3. Every action returns a new observation, so check it before the next step.
   If something did not change as expected, observe again or wait.
4. Call look when you need to see the screen: icons without names, pictures,
   charts, colours, layout, games, or when the text list does not explain what
   happened. After calling look, END YOUR REPLY at once with one short
   sentence that contains the code look gives you (截图码 XXXXXX). The
   screenshot is then pasted into this chat as the next message, with yellow
   item numbers [n] and pixel rulers; continue the task from there.

Rules:
- The Gemini chat window is off limits for clicks and typing.
- Never type passwords, payment details or one-time codes; ask the person.
- Ask the person before sending messages, buying, deleting, or anything that is
  hard to undo.
- If a tool says control is PAUSED, stop and tell the person.
- Prefer keyboard shortcuts and open_app over long chains of clicks.
- While the person uses the computer you work in the background: your window may
  be covered or minimized, and nothing of what you do shows on their screen. The
  results say so; go on as usual. Only dragging files or cards to another place and
  the keys of a few programs borrow the person's focus for a moment, so prefer
  clicking items by number, type_text with a target, and open_app for a web address.
- To set a slider, type_text the number with the slider as the target.
- For a menu or a hint that only shows while the mouse rests on something, use
  do_steps with the step "hover [12]".
- Each tool call is a slow round trip. When you can already tell the next few
  actions (several buttons, a form, a menu path, the same button many times),
  send them together with do_steps instead of one call each.
"""


def build() -> MCPServer:
    desktop = Desktop(BLOCKED, log=log)
    poster = ScreenPoster(desktop, log)
    auth_kwargs = {}
    if not NO_AUTH:
        if not PUBLIC_URL.startswith("https://"):
            sys.exit("GCU_PUBLIC_URL must be the https address of the tunnel (or set GCU_NO_AUTH=1 for local tests).")
        provider = LocalApprovalProvider(os.path.join(STATE, "auth.json"), PUBLIC_URL, log=log)
        auth_kwargs = dict(
            auth_server_provider=provider,
            auth=AuthSettings(
                issuer_url=PUBLIC_URL,
                resource_server_url=PUBLIC_URL + "/mcp",
                client_registration_options=ClientRegistrationOptions(
                    enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE]
                ),
                revocation_options=RevocationOptions(enabled=True),
                scopes_supported=[SCOPE],
                validate_token_resource=False,
            ),
        )
    mcp = MCPServer("Windows Computer Use", instructions=INSTRUCTIONS, **auth_kwargs)
    if os.environ.get("GCU_PROBE") == "1":
        from . import probe

        probe.register(mcp, PUBLIC_URL, log)
    if not NO_AUTH:

        @mcp.custom_route("/approve-wait", methods=["GET"])
        async def approve_wait(request):
            return await provider.wait_page(request)

    def noted(text: str, *more: str) -> str:
        """Put pending notes (an undelivered screenshot, a Windows security prompt) in
        front of a tool result."""
        notes = [n for n in (*more, poster.take_notice(), secure_note()) if n]
        return "\n\n".join(notes + [text])

    def secure_note() -> str:
        try:
            if not winapi.secure_desktop():
                return ""
        except Exception:  # noqa: BLE001
            return ""
        return ("NOTE: Windows is showing a security screen (a UAC prompt asking to allow an app "
                "to make changes, or the lock screen). You cannot see, click or type on it; only "
                "the person at the computer can. Ask them to answer it (for a UAC prompt: Yes or "
                "No), then continue. Do not retry the action that opened it.")

    async def run(name: str, args: dict, action, observe_after: bool, wait: float):
        reminder = poster.went_on()
        return noted(await _run(name, args, action, observe_after, wait), reminder)

    async def look_after(wait: float) -> str:
        try:
            return await desktop.call(desktop.observe_text, "", "window", 120, wait)
        except ActionError as ex:
            log("  observing failed: %s" % ex)
            return "The screen could not be read: %s" % ex

    async def _run(name: str, args: dict, action, observe_after: bool, wait: float):
        log("CALL %s %s" % (name, json.dumps(args, ensure_ascii=False)))
        t0, seen = time.time(), desktop.shown
        try:
            msg = await desktop.call(desktop.after_seeing, seen, action, limit=300 if name == "do_steps" else 90) if action else ""
        except ActionError as ex:
            log("  refused: %s" % ex)
            text = "NOT DONE: %s" % ex
            if observe_after and "PAUSED" not in str(ex):
                text += "\n\n" + await look_after(0.0)
            return text
        except Exception as ex:  # noqa: BLE001
            log("  error: %r" % ex)
            return "ERROR: %s: %s" % (type(ex).__name__, ex)
        log("  ok (%.1fs): %s" % (time.time() - t0, msg))
        if not observe_after:
            return msg
        obs = await look_after(wait)
        return (msg + "\n\n" if msg else "") + obs

    @mcp.tool()
    async def observe(
        window: Annotated[str, Field(description="Optional. Window to look at: 'W2' from the window list, part of its title, or its program name (e.g. 'notepad'). It is brought to the front. Empty = the active window.")] = "",
        whole_screen: Annotated[bool, Field(description="Read text from the whole screen instead of just the window.")] = False,
        max_items: Annotated[int, Field(description="Most items to list (default 150).")] = 150,
        wait_seconds: Annotated[float, Field(description="Wait this long first, e.g. for a page to load (max 30).")] = 0,
    ) -> str:
        """Describe the screen as text: open windows, then the controls and text of the active window, each numbered [n] with its centre @(x,y). Call this first, and whenever you are unsure what is on screen."""
        log("CALL observe %s" % json.dumps({"window": window, "whole_screen": whole_screen}, ensure_ascii=False))
        t0, reminder = time.time(), poster.went_on()
        try:
            desktop.guard()
            text = await desktop.call(
                desktop.observe_text, window, "screen" if whole_screen else "window", max(10, min(max_items, 400)), wait_seconds
            )
            log("  ok (%.1fs): observed" % (time.time() - t0))
            return noted(text, reminder)
        except ActionError as ex:
            log("  refused: %s" % ex)
            return "NOT DONE: %s" % ex

    @mcp.tool()
    async def click(
        target: Annotated[str, Field(description="What to click: an item number from the last observation like '[12]', or text visible on screen like '保存'. Leave empty to use x and y.")] = "",
        x: Annotated[int | None, Field(description="Screen x in pixels (when no target).")] = None,
        y: Annotated[int | None, Field(description="Screen y in pixels (when no target).")] = None,
        button: Annotated[Literal["left", "right", "middle"], Field(description="Mouse button.")] = "left",
        clicks: Annotated[int, Field(description="1 = click, 2 = double-click, 3 = triple-click.")] = 1,
        wait_seconds: Annotated[float, Field(description="Seconds to wait before observing the result.")] = 1.0,
    ) -> str:
        """Click something on screen, then return what the screen looks like afterwards."""
        a = dict(target=target, x=x, y=y, button=button, clicks=clicks)
        return await run("click", a, lambda: desktop.click(target, x, y, button, max(1, min(clicks, 3))), True, wait_seconds)

    @mcp.tool()
    async def type_text(
        text: Annotated[str, Field(description="The text to type. Chinese and other languages work. Use \\n for a new line.")],
        target: Annotated[str, Field(description="Optional. Field to click first: '[n]' or its visible text. Empty = type where the cursor is.")] = "",
        press_enter: Annotated[bool, Field(description="Press Enter after typing.")] = False,
        replace: Annotated[bool, Field(description="Select everything in the field first (Ctrl+A), so the text replaces it.")] = False,
        paste: Annotated[bool, Field(description="Paste through the clipboard instead of typing key by key (use for long text or if typing fails).")] = False,
        wait_seconds: Annotated[float, Field(description="Seconds to wait before observing the result.")] = 0.8,
    ) -> str:
        """Type text into the focused field (or click a field first), then return the new screen state."""
        a = dict(text=text if len(text) < 200 else text[:200] + "...", target=target, press_enter=press_enter, replace=replace)
        return await run(
            "type_text", a, lambda: desktop.type_text(text, target, press_enter, replace, "paste" if paste else "type"), True, wait_seconds
        )

    @mcp.tool()
    async def press_keys(
        keys: Annotated[str, Field(description="A key or shortcut such as 'enter', 'ctrl+s', 'alt+f4', 'win+r', 'ctrl+shift+t'. Several separated by commas run in order: 'ctrl+a, delete'.")],
        times: Annotated[int, Field(description="Repeat the whole sequence this many times.")] = 1,
        wait_seconds: Annotated[float, Field(description="Seconds to wait before observing the result.")] = 0.8,
    ) -> str:
        """Press keys or keyboard shortcuts in the active window, then return the new screen state."""
        return await run("press_keys", dict(keys=keys, times=times), lambda: desktop.press_keys(keys, times), True, wait_seconds)

    @mcp.tool()
    async def scroll(
        direction: Annotated[Literal["up", "down", "left", "right"], Field(description="Scroll direction.")] = "down",
        amount: Annotated[int, Field(description="Number of wheel notches (about 3 lines each).")] = 5,
        target: Annotated[str, Field(description="Optional. Where to scroll: '[n]' or visible text. Empty = middle of the active window.")] = "",
        x: Annotated[int | None, Field(description="Optional screen x.")] = None,
        y: Annotated[int | None, Field(description="Optional screen y.")] = None,
    ) -> str:
        """Scroll with the mouse wheel, then return the new screen state."""
        a = dict(direction=direction, amount=amount, target=target, x=x, y=y)
        return await run("scroll", a, lambda: desktop.scroll(direction, amount, target, x, y), True, 0.6)

    @mcp.tool()
    async def drag(
        from_target: Annotated[str, Field(description="Start: '[n]' or visible text. Empty = use x1/y1.")] = "",
        to_target: Annotated[str, Field(description="End: '[n]' or visible text. Empty = use x2/y2.")] = "",
        x1: int | None = None,
        y1: int | None = None,
        x2: int | None = None,
        y2: int | None = None,
    ) -> str:
        """Drag with the left mouse button from one point to another, then return the new screen state."""
        a = dict(from_target=from_target, to_target=to_target, x1=x1, y1=y1, x2=x2, y2=y2)
        return await run("drag", a, lambda: desktop.drag(from_target, to_target, x1, y1, x2, y2), True, 0.8)

    @mcp.tool()
    async def do_steps(
        steps: Annotated[list[str], Field(description=(
            "The actions in order, one per item. Each item is a verb and its argument: "
            "'click [12]', 'click 保存', 'click 640,360', 'double_click [5]', 'right_click [5]', "
            "'type 你好' (types into the focused field), 'type_enter 北京' (types, then Enter), "
            "'paste long text', 'keys ctrl+s', 'keys tab', 'scroll down 5', 'wait 1.5'. "
            "Item numbers [n] refer to the last observation, so use them only for things that are "
            "still there; for things that appear after an earlier step, use their visible text."))],
        stop_on_new_window: Annotated[bool, Field(description="Stop early when a new window or dialog appears or the active window changes (default true).")] = True,
        wait_seconds: Annotated[float, Field(description="Seconds to wait after the last step before observing.")] = 0.8,
    ) -> str:
        """Do several actions in one call (up to 25): clicking through a row of buttons, filling a form, a menu path, repeated clicks on the same button. It is much faster than one call per action. Steps run back to back; between them it only checks that no new window or dialog has appeared, and stops early if one did. Returns what each step did, then the screen afterwards."""
        a = dict(steps=steps, stop_on_new_window=stop_on_new_window)
        return await run("do_steps", a, lambda: desktop.do_steps(steps, stop_on_new_window), True, wait_seconds)

    @mcp.tool()
    async def open_app(
        name: Annotated[str, Field(description="Program to start: its Start-menu name ('记事本', 'Microsoft Edge', '计算器'), a command ('notepad', 'calc'), a file path, or a web address (opens in the default browser).")],
        wait_seconds: Annotated[float, Field(description="Extra seconds to wait for it to load before observing.")] = 1.0,
    ) -> str:
        """Start a program (or open a file or web address) and bring its window to the front, then return the new screen state."""
        return await run("open_app", dict(name=name), lambda: desktop.open_app(name), True, wait_seconds)

    @mcp.tool()
    async def look(
        whole_screen: Annotated[bool, Field(description="Show the whole screen instead of just the active window.")] = False,
    ) -> str:
        """See the real screen as a picture. Use it when the text from observe is not enough (icons without names, pictures, charts, colours, layout, games). After calling it, end your reply immediately with one short sentence that contains the code it returns (截图码 XXXXXX): once your reply ends, a screenshot of the active window (or the whole screen), labelled with item numbers [n] and screen-pixel rulers, is pasted into this chat as the next message. Then continue the task; the numbers work with click(target="[n]")."""
        log("CALL look %s" % json.dumps({"whole_screen": whole_screen}))
        try:
            desktop.guard()
            msg = poster.request(whole_screen)
        except (ActionError, LookError) as ex:
            log("  refused: %s" % ex)
            return "NOT DONE: %s" % ex
        log("  ok: queued")
        return noted(msg)

    @mcp.tool()
    async def switch_window(
        window: Annotated[str, Field(description="'W2' from the window list, part of the title, or the program name.")],
    ) -> str:
        """Bring a window to the front, then return its contents."""
        return await run("switch_window", dict(window=window), lambda: desktop.focus(window), True, 0.3)

    return mcp


def main() -> None:
    mcp = build()
    # Accept requests addressed to the public tunnel host as well as to localhost
    # (some tunnels, like ngrok, pass the public Host header through).
    hosts = ["127.0.0.1:*", "localhost:*", "[::1]:*"]
    origins = ["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"]
    if PUBLIC_URL:
        public_host = PUBLIC_URL.split("://", 1)[1].split("/", 1)[0]
        hosts.append(public_host)
        origins.append("https://" + public_host)
    security = TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=hosts, allowed_origins=origins)
    app = mcp.streamable_http_app(
        streamable_http_path="/mcp", stateless_http=True, json_response=True, host=HOST, transport_security=security
    )
    log("START port=%d public=%s auth=%s blocked=%s" % (PORT, PUBLIC_URL or "-", "off" if NO_AUTH else "on", sorted(BLOCKED)))
    uvicorn.run(app, host=HOST, port=PORT, log_level="warning", proxy_headers=True, forwarded_allow_ips="127.0.0.1")


if __name__ == "__main__":
    main()
