"""OAuth for the MCP server, approved by the person sitting at the computer.

The server is reachable from the internet (Gemini calls it from Google's
cloud), so every MCP request needs a bearer token. Gemini gets one through
the normal MCP OAuth flow. The approval step does not ask for a password:
it shows a Yes/No box on this computer's screen, so only someone at the
computer can let a new client in.

Tokens are stored hashed in state/auth.json. Delete that file to sign
every client out.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import secrets
import threading
import time

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

from . import winapi

ACCESS_TTL = 12 * 3600
REFRESH_TTL = 30 * 24 * 3600
CODE_TTL = 300
MAX_CLIENTS = 30
APPROVAL_TTL = 15 * 60  # how long a sign-in may wait for the person to approve it
SCOPE = "computer"


def _h(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class LocalApprovalProvider:
    def __init__(self, state_path: str, public_url: str, log=print):
        self.path = state_path
        self.public_url = public_url.rstrip("/")
        self.log = log
        self._lock = threading.Lock()
        self.pending: dict[str, dict] = {}
        self.clients: dict[str, OAuthClientInformationFull] = {}
        self.codes: dict[str, AuthorizationCode] = {}
        self.access: dict[str, dict] = {}  # hash -> {client_id, scopes, expires_at, resource}
        self.refresh: dict[str, dict] = {}
        self._load()

    # ------------------------------------------------------------ storage

    def _load(self):
        if not os.path.exists(self.path):
            return
        with open(self.path, encoding="utf-8") as f:
            data = json.load(f)
        for c in data.get("clients", []):
            info = OAuthClientInformationFull.model_validate(c)
            self.clients[info.client_id] = info
        now = time.time()
        self.access = {k: v for k, v in data.get("access", {}).items() if v["expires_at"] > now}
        self.refresh = {k: v for k, v in data.get("refresh", {}).items() if v["expires_at"] > now}

    def _save(self):
        with self._lock:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "clients": [c.model_dump(mode="json", exclude_none=True) for c in self.clients.values()],
                        "access": self.access,
                        "refresh": self.refresh,
                    },
                    f,
                    indent=1,
                )
            os.replace(tmp, self.path)

    # ------------------------------------------------------------ clients

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        return self.clients.get(client_id)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        if len(self.clients) >= MAX_CLIENTS:
            raise RegistrationError(error="invalid_client_metadata", error_description="Too many registered clients")
        self.clients[client_info.client_id] = client_info
        self.log("AUTH registered client %s name=%r redirect=%s" % (
            client_info.client_id, client_info.client_name, [str(u) for u in client_info.redirect_uris or []]))
        self._save()

    # ------------------------------------------------------------ authorize
    #
    # The authorize request does not block. The browser is sent to
    # /approve-wait, a small page that reloads every few seconds until the
    # person at the computer approves (on-screen box or `python -m gcu.approve`)
    # or the request expires. Then the page redirects back to the client with
    # the code (or with access_denied).

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        for old in list(self.pending.values()):
            self._finish(old, "denied", "replaced by a newer sign-in")
        req_id = secrets.token_urlsafe(16)
        name = client.client_name or client.client_id
        rec = {"id": req_id, "client_id": client.client_id, "client_name": name, "params": params,
               "created": time.time(), "status": "waiting", "how": ""}
        self.pending[req_id] = rec
        state_dir = os.path.dirname(self.path)
        with open(os.path.join(state_dir, "pending-approval.json"), "w", encoding="utf-8") as f:
            json.dump({"id": req_id, "client_id": client.client_id, "client_name": name,
                       "redirect_uri": str(params.redirect_uri),
                       "requested_at": time.strftime("%Y-%m-%d %H:%M:%S")}, f, indent=1)
        self.log("AUTH approval requested by client %s (%s) redirect=%s" % (client.client_id, name, params.redirect_uri))
        asyncio.get_running_loop().run_in_executor(None, self._ask_on_screen, rec)
        return self.public_url + "/approve-wait?id=" + req_id

    def _ask_on_screen(self, rec: dict) -> None:
        redirect = str(rec["params"].redirect_uri)
        host = redirect.split("/")[2] if "//" in redirect else redirect
        text = (
            "\"%s\" wants to control this computer through Gemini Computer Use.\n\n"
            "It will be able to see the screen and use the mouse and keyboard.\n"
            "Sign-in returns to: %s\n\n"
            "Allow it?  (Only click Yes if you just connected this app in Gemini.)\n"
            "This request expires in %d minutes." % (rec["client_name"], host, APPROVAL_TTL // 60)
        )
        code = winapi.message_box_code(text, winapi.APPROVAL_TITLE, APPROVAL_TTL * 1000)
        if rec["status"] != "waiting":
            return
        if code == 6:
            self._finish(rec, "approved", "on-screen box")
        elif code == 7:
            self._finish(rec, "denied", "No clicked on the computer")

    def _finish(self, rec: dict, status: str, how: str) -> None:
        if rec["status"] != "waiting":
            return
        rec["status"], rec["how"] = status, how
        self.log("AUTH approval %s for client %s (%s)" % (status.upper(), rec["client_id"], how))
        winapi.close_window_titled(winapi.APPROVAL_TITLE)
        state_dir = os.path.dirname(self.path)
        for p in (os.path.join(state_dir, "pending-approval.json"), os.path.join(state_dir, "approve-" + rec["id"])):
            try:
                os.remove(p)
            except OSError:
                pass

    def _poll(self, rec: dict) -> None:
        if rec["status"] != "waiting":
            return
        if os.path.exists(os.path.join(os.path.dirname(self.path), "approve-" + rec["id"])):
            self._finish(rec, "approved", "approval command")
        elif time.time() > rec["created"] + APPROVAL_TTL:
            self._finish(rec, "denied", "timed out")

    async def wait_page(self, request):
        from starlette.responses import HTMLResponse, RedirectResponse

        rec = self.pending.get(request.query_params.get("id", ""))
        if rec is None:
            return HTMLResponse(_page("This sign-in request is unknown or already finished.",
                                      "这个登录请求不存在或已经结束。请回到 Gemini 重新关联。"), status_code=404)
        self._poll(rec)
        params = rec["params"]
        if rec["status"] == "waiting":
            return HTMLResponse(_page("Waiting for approval on the computer...",
                                      "正在等待电脑上的批准：请在电脑屏幕弹出的对话框里点\u201c是\u201d，"
                                      "或在电脑上运行 python -m gcu.approve。", refresh=True))
        self.pending.pop(rec["id"], None)
        if rec["status"] == "denied":
            return RedirectResponse(construct_redirect_uri(
                str(params.redirect_uri), error="access_denied",
                error_description="Not approved on the computer (%s)" % rec["how"], state=params.state), status_code=302)
        code = secrets.token_urlsafe(32)
        self.codes[code] = AuthorizationCode(
            code=code,
            scopes=params.scopes or [SCOPE],
            expires_at=time.time() + CODE_TTL,
            client_id=rec["client_id"],
            code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            resource=params.resource,
        )
        return RedirectResponse(construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state), status_code=302)

    async def load_authorization_code(self, client: OAuthClientInformationFull, authorization_code: str):
        c = self.codes.get(authorization_code)
        if c is None or c.client_id != client.client_id or c.expires_at < time.time():
            return None
        return c

    def _issue(self, client_id: str, scopes: list[str], resource: str | None) -> OAuthToken:
        access = secrets.token_urlsafe(40)
        refresh = secrets.token_urlsafe(40)
        now = int(time.time())
        self.access[_h(access)] = {"client_id": client_id, "scopes": scopes, "expires_at": now + ACCESS_TTL, "resource": resource}
        self.refresh[_h(refresh)] = {"client_id": client_id, "scopes": scopes, "expires_at": now + REFRESH_TTL, "resource": resource}
        self._save()
        return OAuthToken(
            access_token=access, token_type="Bearer", expires_in=ACCESS_TTL, refresh_token=refresh, scope=" ".join(scopes)
        )

    async def exchange_authorization_code(self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode) -> OAuthToken:
        if self.codes.pop(authorization_code.code, None) is None:
            raise TokenError(error="invalid_grant", error_description="Code already used")
        self.log("AUTH issued tokens to client %s" % client.client_id)
        return self._issue(client.client_id, authorization_code.scopes, authorization_code.resource)

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str):
        rec = self.refresh.get(_h(refresh_token))
        if not rec or rec["client_id"] != client.client_id or rec["expires_at"] < time.time():
            return None
        return RefreshToken(token=refresh_token, client_id=rec["client_id"], scopes=rec["scopes"],
                            expires_at=rec["expires_at"], resource=rec.get("resource"))

    async def exchange_refresh_token(self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]) -> OAuthToken:
        self.refresh.pop(_h(refresh_token.token), None)
        return self._issue(client.client_id, scopes or refresh_token.scopes, refresh_token.resource)

    async def load_access_token(self, token: str) -> AccessToken | None:
        rec = self.access.get(_h(token))
        if not rec or rec["expires_at"] < time.time():
            return None
        return AccessToken(token=token, client_id=rec["client_id"], scopes=rec["scopes"],
                           expires_at=rec["expires_at"], resource=rec.get("resource"))

    async def revoke_token(self, token) -> None:
        self.access.pop(_h(token.token), None)
        self.refresh.pop(_h(token.token), None)
        self._save()


def _page(en: str, zh: str, refresh: bool = False) -> str:
    meta = '<meta http-equiv="refresh" content="3">' if refresh else ""
    return (
        '<!doctype html><html><head><meta charset="utf-8">%s<title>Gemini Computer Use</title>'
        '<style>body{font-family:system-ui,sans-serif;max-width:34em;margin:4em auto;padding:0 1em;line-height:1.6}</style>'
        "</head><body><h2>Gemini Computer Use</h2><p>%s</p><p>%s</p></body></html>" % (meta, zh, en)
    )
