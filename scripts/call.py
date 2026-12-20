"""Call a tool on the computer-use MCP server from the command line (for testing).

  python scripts/call.py http://127.0.0.1:8766/mcp observe '{"max_items": 40}'
  python scripts/call.py http://127.0.0.1:8766/mcp --list

Set GCU_TOKEN to send a bearer token.
"""

import json
import os
import sys
import time
import urllib.request


def rpc(url: str, method: str, params: dict | None = None, rid: int = 1):
    body = {"jsonrpc": "2.0", "method": method, "params": params or {}}
    if rid is not None:
        body["id"] = rid
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
               "MCP-Protocol-Version": "2025-11-25"}
    if os.environ.get("GCU_TOKEN"):
        headers["Authorization"] = "Bearer " + os.environ["GCU_TOKEN"]
    req = urllib.request.Request(url, json.dumps(body).encode(), headers)
    with urllib.request.urlopen(req, timeout=120) as r:
        raw = r.read().decode("utf-8")
    return json.loads(raw) if raw.strip() else None


def main():
    url = sys.argv[1]
    rpc(url, "initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                            "clientInfo": {"name": "call.py", "version": "0"}})
    if sys.argv[2] == "--list":
        res = rpc(url, "tools/list", {}, 2)
        for t in res["result"]["tools"]:
            print(t["name"], "-", t.get("description", "")[:100])
            print("   args:", ", ".join(t["inputSchema"].get("properties", {})))
        return
    name = sys.argv[2]
    args = json.loads(sys.argv[3]) if len(sys.argv) > 3 else {}
    t = time.time()
    res = rpc(url, "tools/call", {"name": name, "arguments": args}, 3)
    if "error" in res:
        print("RPC ERROR", res["error"])
        return
    for c in res["result"]["content"]:
        print(c.get("text", c))
    print("--- %.1fs, isError=%s" % (time.time() - t, res["result"].get("isError")))


if __name__ == "__main__":
    main()
