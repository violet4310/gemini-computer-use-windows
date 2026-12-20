"""End-to-end check against a running server: open a scratch file in Notepad,
type Chinese and English text, save it, read the file back, close the tab.

  python scripts/test_notepad.py http://127.0.0.1:8766/mcp <scratch-file-path>

Notepad is started directly with the scratch file so that typing can only
land in that file (Notepad may also restore other tabs; they are not touched).
"""

import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))
from call import rpc  # noqa: E402


def tool(url, _tool, **args):
    t = time.time()
    res = rpc(url, "tools/call", {"name": _tool, "arguments": args}, 9)
    text = "\n".join(c.get("text", "") for c in res["result"]["content"])
    head = text.split("\n\n")[0]
    print("== %s %s (%.1fs)\n   %s" % (_tool, args, time.time() - t, head[:300]))
    return text


def main():
    url, path = sys.argv[1], sys.argv[2]
    with open(path, "w", encoding="utf-8") as f:
        f.write("")
    name = os.path.basename(path)
    rpc(url, "initialize", {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}})
    subprocess.Popen(["notepad.exe", path])
    time.sleep(2.5)
    obs = tool(url, "switch_window", window=name)
    if "NOT DONE" in obs or name not in obs.split("Contents of")[-1][:120]:
        print(obs[:1500])
        sys.exit("Notepad with the scratch file is not in front; stopping before typing.")
    phrase = "你好，Gemini 电脑操作测试 123"
    tool(url, "type_text", text=phrase, target="文本编辑器", wait_seconds=0.5)
    tool(url, "press_keys", keys="ctrl+s", wait_seconds=1.0)
    time.sleep(0.5)
    with open(path, encoding="utf-8-sig") as f:
        saved = f.read()
    print("   file now contains:", repr(saved))
    print("   MATCH" if saved.strip() == phrase else "   MISMATCH")
    obs = tool(url, "click", target="text that is not on screen xyz")
    obs = tool(url, "switch_window", window=name)
    obs = tool(url, "press_keys", keys="ctrl+w", wait_seconds=0.8)


if __name__ == "__main__":
    main()
