"""Walk through the MCP OAuth flow the way a client like Gemini does, over the
public tunnel URL, and approve it with the local approval file.

  python scripts/test_oauth.py https://xxxx.trycloudflare.com
"""

import base64
import hashlib
import json
import os
import secrets
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

STATE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "state")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


opener = urllib.request.build_opener(NoRedirect)


def http(method, url, data=None, headers=None, form=False):
    headers = dict(headers or {})
    body = None
    if data is not None:
        if form:
            body = urllib.parse.urlencode(data).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        else:
            body = json.dumps(data).encode()
            headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, body, headers, method=method)
    try:
        r = opener.open(req, timeout=110)
        return r.status, dict(r.headers), r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read().decode()


def main():
    base = sys.argv[1].rstrip("/")
    mcp = base + "/mcp"
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "oauth-test", "version": "0"}}}
    acc = {"Accept": "application/json, text/event-stream"}
    s, h, b = http("POST", mcp, init, acc)
    print("1. MCP without token ->", s, h.get("WWW-Authenticate") or h.get("www-authenticate"))
    s, h, b = http("GET", base + "/.well-known/oauth-protected-resource/mcp")
    print("2. resource metadata ->", s, b[:200])
    s, h, b = http("GET", base + "/.well-known/oauth-authorization-server")
    meta = json.loads(b)
    print("3. AS metadata ->", s, {k: meta.get(k) for k in ("issuer", "authorization_endpoint", "token_endpoint", "registration_endpoint")})
    redirect = "https://example.invalid/callback"
    s, h, b = http("POST", meta["registration_endpoint"], {
        "client_name": "oauth-test", "redirect_uris": [redirect], "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"], "token_endpoint_auth_method": "none"})
    client = json.loads(b)
    print("4. register ->", s, client.get("client_id"))
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    q = urllib.parse.urlencode({"response_type": "code", "client_id": client["client_id"], "redirect_uri": redirect,
                                "code_challenge": challenge, "code_challenge_method": "S256", "state": "xyz",
                                "scope": "computer", "resource": mcp})

    def approve_soon():
        for _ in range(60):
            time.sleep(0.5)
            p = os.path.join(STATE, "pending-approval.json")
            if os.path.exists(p):
                with open(p, encoding="utf-8") as f:
                    req = json.load(f)
                if req.get("client_id") == client["client_id"]:
                    time.sleep(1.5)  # leave the box on screen briefly
                    open(os.path.join(STATE, "approve-" + req["id"]), "w").close()
                    print("   (approved via local file)")
                    return

    threading.Thread(target=approve_soon, daemon=True).start()
    s, h, b = http("GET", meta["authorization_endpoint"] + "?" + q)
    loc = h.get("Location") or h.get("location") or ""
    print("5. authorize ->", s, loc[:100])
    for _ in range(40):  # the waiting page reloads until the request is approved
        s, h, b = http("GET", loc)
        nxt = h.get("Location") or h.get("location") or ""
        if s == 302:
            loc = nxt
            break
        time.sleep(1)
    print("5b. waiting page ->", s, loc[:100])
    code = urllib.parse.parse_qs(urllib.parse.urlparse(loc).query).get("code", [""])[0]
    s, h, b = http("POST", meta["token_endpoint"], {
        "grant_type": "authorization_code", "code": code, "redirect_uri": redirect, "client_id": client["client_id"],
        "code_verifier": verifier, "resource": mcp}, form=True)
    tok = json.loads(b)
    print("6. token ->", s, {k: (v[:6] + "..." if isinstance(v, str) and k.endswith("token") else v) for k, v in tok.items()})
    auth = dict(acc, Authorization="Bearer " + tok["access_token"], **{"MCP-Protocol-Version": "2025-11-25"})
    s, h, b = http("POST", mcp, init, auth)
    print("7. MCP initialize with token ->", s, b[:120])
    s, h, b = http("POST", mcp, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}, auth)
    print("8. tools/list ->", s, [t["name"] for t in json.loads(b)["result"]["tools"]])
    s, h, b = http("POST", mcp, {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                                 "params": {"name": "observe", "arguments": {"max_items": 5}}}, auth)
    print("9. observe ->", s, json.loads(b)["result"]["content"][0]["text"][:300].replace("\n", " | "))
    s, h, b = http("POST", meta["token_endpoint"], {"grant_type": "refresh_token", "refresh_token": tok["refresh_token"],
                                                    "client_id": client["client_id"]}, form=True)
    print("10. refresh ->", s, "access_token" in b)
    s, h, b = http("POST", mcp, init, dict(acc, Authorization="Bearer wrong-token"))
    print("11. MCP with a wrong token ->", s)


if __name__ == "__main__":
    main()
