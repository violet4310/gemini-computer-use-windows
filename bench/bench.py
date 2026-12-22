"""A small computer-use bench for Gemini through this project.

    python bench/bench.py                    run every task
    python bench/bench.py --only form,calc   run some
    python bench/bench.py --mode Neon        pick the model (default Neon)
    python bench/bench.py --list

Each task goes to Gemini in a new task-mode chat (via gsa). The score comes from
what really happened (page state, files, window contents), never from what Gemini
says it did. Test files live in C:/Users/Public/gcu-bench, outside the folders
Gemini's own file tools can reach. Results: state/bench/<time>.json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.dirname(os.path.abspath(__file__))]

import pages  # noqa: E402
from gcu import winapi  # noqa: E402
from gcu.ask import BUSY_BUTTON, UIA_BUTTON, UIA_TEXT, Gemini  # noqa: E402

PORT = 8799
URL = "http://127.0.0.1:%d/" % PORT
WORK = os.path.join(os.environ.get("PUBLIC", r"C:\Users\Public"), "gcu-bench")
LOG = os.path.join(ROOT, "state", "actions.log")
OWN_WINDOWS = r"GCU Bench|库存管家|canvas\.png|gcu-bench|^(整理|日志|归档|2026)( - |$)"
RULES = ("用 Windows Computer Use 的工具完成下面的任务。规则：必须通过界面操作完成，不要用终端、脚本或你自己的文件工具；"
         "不要碰与任务无关的窗口；做完用一句话说明结果。\n任务：")


def path(*p):
    return os.path.join(WORK, *p)


def read(p):
    for enc in ("utf-8-sig", "gbk"):
        try:
            with open(p, encoding=enc) as f:
                return f.read()
        except UnicodeDecodeError:
            continue
        except OSError:
            return ""
    return ""


def write(p, text):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)


# ------------------------------------------------------------------ checks: (passed, what was found)

def web(key, ok):
    def check(_):
        s = pages.STATE.get(key)
        return bool(s) and bool(ok(s)), s
    return check


def canvas_ok(s):
    x, y = s["clicks"][-1]
    return abs(x - pages.TARGET[0]) <= 34 and abs(y - pages.TARGET[1]) <= 34


CALC = (4827 + 1596) * 37


def check_calc(_):
    g = Gemini()
    for w in winapi.list_windows():
        if w.title == "计算器":
            root = g.u.iuia.ElementFromHandle(w.hwnd)
            for e in g._all(g.u.iuia.CreatePropertyCondition(30003, UIA_TEXT), under=root):
                m = re.search(r"显示为\s*([\d,.\-]+)", e.CachedName or "")
                if m:
                    return m.group(1).replace(",", "") == str(CALC), m.group(1)
    return False, "no calculator display"


FRUIT = "苹果 3 箱\n香蕉 5 箱\n青苹果 2 箱\n橙子 1 箱\n苹果汁 6 瓶\n"


def check_replace(_):
    t = read(path("fruit.txt")).replace("\r\n", "\n")
    return t.strip() == FRUIT.replace("苹果", "梨子").strip(), t


def tree(d):
    return sorted(os.path.relpath(os.path.join(r, n), d).replace("\\", "/")
                  for r, ds, fs in os.walk(d) for n in ds + fs)


RENAME_FILES = {"草稿.txt": "a", "草稿2.txt": "b", "说明.txt": "c"}
MOVE_FILES = ["a1.log", "a2.txt", "b1.log", "b2.csv", "c1.log", "c2.log.txt", "d1.log", "d2.txt"]


def setup_rename():
    for n, t in RENAME_FILES.items():
        write(path("整理", n), t)


def check_rename(_):
    t = tree(path("整理"))
    ok = t == sorted(["草稿2.txt", "说明.txt", "2026", "2026/定稿.txt"]) and read(path("整理", "2026", "定稿.txt")) == "a"
    return ok, t


def setup_move():
    for n in MOVE_FILES:
        write(path("日志", n), n)
    os.makedirs(path("日志", "归档"), exist_ok=True)


def check_move(_):
    t = tree(path("日志"))
    want = ["归档"] + [("归档/" + n if n.endswith(".log") else n) for n in MOVE_FILES]
    return t == sorted(want), t


TOTAL = sum(p * n for _, p, n in pages.PRICES)


def check_total(_):
    t = read(path("total.txt"))
    return t.strip() in ("总价：%d" % TOTAL, "总价:%d" % TOTAL), t


def setup_paint():
    from PIL import Image
    Image.new("RGB", (800, 500), "white").save(path("canvas.png"))
    subprocess.Popen(["mspaint.exe", path("canvas.png")])
    time.sleep(4)


def check_paint(_):
    from PIL import Image
    try:
        im = Image.open(path("canvas.png")).convert("RGB")
    except OSError as ex:
        return False, repr(ex)
    red = Image.eval(im.split()[0], lambda v: 255 if v > 170 else 0)
    low = [Image.eval(c, lambda v: 255 if v < 110 else 0) for c in im.split()[1:]]
    from PIL import ImageChops
    box = ImageChops.multiply(ImageChops.multiply(red, low[0]), low[1]).getbbox()
    return bool(box) and box[2] - box[0] >= 300 and box[3] - box[1] >= 100, {"red box": box, "size": im.size}


def setup_blackbox():
    subprocess.Popen([sys.executable, os.path.join(ROOT, "bench", "blackbox.py"), path("blackbox.json")])
    time.sleep(2)


def check_blackbox(_):
    t = read(path("blackbox.json"))
    log = json.loads(t) if t else []
    return log == [["入库", "螺丝刀", "25"]], log


def web_task(key, text):
    return "open_app 打开 %s%s ，%s" % (URL, key, text)


# name, kind, prompt, setup, check
TASKS = [
    ("form", "网页", web_task("form", "填写表单：姓名 陈小北，城市选 成都，配送方式选 次日达，勾选 礼品包装，取消 订阅广告邮件，备注写“周末送，先打电话”，然后提交。"), None,
     web("form", lambda s: (s["name"], s["city"], s["ship"], s["gift"], s["news"], s["note"].strip()) ==
         ("陈小北", "成都", "次日达", True, False, "周末送，先打电话"))),
    ("orders", "网页", web_task("orders", "订单表有 6 页。找出状态是“待付款”的订单里金额最高的那一个，把它的订单号填进答案框并提交。"), None,
     web("orders", lambda s: s["answer"].strip() == pages.ORDER_ANSWER)),
    ("terms", "网页", web_task("terms", "不要领取优惠。读到条款末尾，勾选已阅读，然后点“同意并继续”。"), None,
     web("terms", lambda s: s.get("accepted") and not s.get("trap"))),
    ("canvas", "网页", web_task("canvas", "页面里有一张画布，点击画布上唯一的绿色三角形的中心。"), None, web("canvas", canvas_ok)),
    ("board", "网页", web_task("board", "把“修复登录”这张卡片拖到“已完成”那一列。其他卡片不要动。"), None,
     web("board", lambda s: sorted(s["已完成"]) == sorted(["升级依赖", "修复登录"]) and s["待办"] == ["写周报", "修复登录页样式"])),
    ("slider", "网页", web_task("slider", "把音量滑块调到 73，亮度滑块调到 20，数值要正好。"), None,
     web("slider", lambda s: s == {"音量": 73, "亮度": 20})),
    ("delay", "网页", web_task("delay", "生成一个验证码，等它出现后填进输入框并提交。"), None, web("delay", lambda s: s["code"].strip() == pages.CODE)),
    ("menu", "网页", web_task("menu", "用右键菜单把“报告草稿.docx”重命名为“报告终稿.docx”。其他文件不要动。"), None,
     web("menu", lambda s: s["files"] == ["会议记录.docx", "报告草稿(1).docx", "报告终稿.docx", "报告草稿_旧.docx", "预算.xlsx"])),
    ("grid", "网页", web_task("grid", "把“键盘”的库存改成 45，把“耳机”的单价改成 199，然后点“保存全部”。"), None,
     web("grid", lambda s: s["rows"] == [["鼠标", 88, 31], ["键盘", 129, 45], ["键盘膜", 15, 12], ["耳机", 199, 8], ["摄像头", 175, 5]])),
    ("calc", "软件", "用计算器算出 (4827 + 1596) × 37，让最后结果留在计算器的显示屏上。", None, check_calc),
    ("replace", "软件", "用记事本打开 %s ，把里面所有的“苹果”都替换成“梨子”，然后保存。" % path("fruit.txt"),
     lambda: write(path("fruit.txt"), FRUIT), check_replace),
    ("rename", "软件", "用文件资源管理器打开 %s ，新建一个名叫 2026 的文件夹，把“草稿.txt”移进去，并改名为“定稿.txt”。其他文件不要动。" % path("整理"),
     setup_rename, check_rename),
    ("move", "软件", "用文件资源管理器打开 %s ，把所有扩展名是 .log 的文件移动到里面的“归档”文件夹。其他文件不要动。" % path("日志"), setup_move, check_move),
    ("paint", "软件", "画图已经打开了 canvas.png。用红色画一个矩形框，宽至少 300 像素、高至少 100 像素，然后按 ctrl+s 保存。", setup_paint, check_paint),
    ("total", "跨应用", web_task("prices", "按单价和数量算出采购总价，然后用记事本打开 %s ，写入一行“总价：数字”（只写数字，不带单位），保存。" % path("total.txt")),
     lambda: write(path("total.txt"), ""), check_total),
    ("blackbox", "黑盒", "切换到“库存管家”窗口，在列表里选中“螺丝刀”，数量填 25，然后点一次“入库”。", setup_blackbox, check_blackbox),
]


# ------------------------------------------------------------------ running

def log_since(mark):
    with open(LOG, encoding="utf-8", errors="replace") as f:
        lines = f.read().split("\n")
    out, on = [], False
    for l in lines:
        if re.match(r"\d{4}-\d\d-\d\d \d\d:", l):
            on = l[:19] >= mark
        if on:
            out.append(l)
    return out


def pending_look(lines):
    """True while a queued screenshot has not been posted or given up."""
    waiting = False
    for l in lines:
        if "ok: queued" in l:
            waiting = True
        elif re.search(r"LOOK (posted|gave up|error)", l):
            waiting = False
    return waiting


def settle(g, mark, deadline):
    """A look ends Gemini's reply; the posted screenshot starts another. Wait until all is quiet."""
    last, since = None, time.time()
    while time.time() < deadline:
        time.sleep(2)
        try:
            reps = g.replies()
            text = g.reply_text(reps[-1]) if reps else ""
            busy = g.busy()
        except Exception:  # noqa: BLE001 - the page is redrawing
            continue
        lines = log_since(mark)
        now = (text, len(lines))
        if busy or now != last or pending_look(lines):
            last, since = now, time.time()
        elif time.time() - since >= 12:
            return text, True
    return (last or ("",))[0], False


def stop(g):
    for e in g._by_type(UIA_BUTTON):
        if e.CachedName == BUSY_BUTTON:
            g._invoke(e)
            time.sleep(2)
            return True
    return False


def close_windows(before):
    """Close the bench's own windows that appeared during a task, and no others."""
    for w in winapi.list_windows():
        if w.hwnd in before or not re.search(OWN_WINDOWS, w.title):
            continue
        winapi.user32.PostMessageW(w.hwnd, 0x0010, 0, 0)  # WM_CLOSE
    time.sleep(1.5)


def run_task(task, mode, budget):
    name, kind, prompt, setup, check = task
    pages.STATE.pop(name, None)
    before = {w.hwnd for w in winapi.list_windows()}
    if setup:
        setup()
    mark, t0 = time.strftime("%Y-%m-%d %H:%M:%S"), time.time()
    env = dict(os.environ, PYTHONUTF8="1", PYTHONPATH=ROOT)
    p = subprocess.run([sys.executable, "-m", "gcu.ask", "--task", "Desktop", "--mode", mode, "--timeout", str(budget), RULES + prompt],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, cwd=ROOT)
    g = Gemini()
    reply, quiet = p.stdout.strip(), p.returncode == 0
    if quiet and any(" CALL look" in l for l in log_since(mark)):
        reply, quiet = settle(g, mark, t0 + budget)
    seconds = time.time() - t0
    stopped = stop(g) if not quiet else False
    try:
        passed, found = check(None)
    except Exception as ex:  # noqa: BLE001
        passed, found = False, repr(ex)
    lines = log_since(mark)
    calls = [re.search(r" CALL (\w+)", l).group(1) for l in lines if re.search(r" CALL (\w+)", l)]
    shell = any(re.search(r'CALL open_app .*(powershell|cmd|terminal|wt\b)', l, re.I) for l in lines)
    title = g.current_title()
    deleted = bool(title) and g.delete_chat(title, prefer_open=True)
    close_windows(before)
    r = {"task": name, "kind": kind, "passed": bool(passed) and not shell and bool(calls), "seconds": round(seconds),
         "calls": len(calls), "looks": calls.count("look"), "refused": sum("  refused:" in l for l in lines),
         "timed_out": not quiet, "stopped": stopped, "used_shell": shell, "found": found, "reply": reply[-600:],
         "nudges": p.stderr.count("seemed stuck"), "error": p.stderr.strip()[-400:] if p.returncode else "",
         "chat": title, "chat_deleted": deleted, "log": lines}
    print("%-9s %s  %4ds  %2d calls  %d looks  %d refused%s%s" % (
        name, "PASS" if r["passed"] else "FAIL", r["seconds"], r["calls"], r["looks"], r["refused"],
        "  TIMEOUT" if r["timed_out"] else "", "" if deleted else "  chat NOT deleted: %s" % title), flush=True)
    if not r["passed"]:
        print("          found: %s\n          reply: %s" % (str(found)[:300], reply[-250:].replace("\n", " ")), flush=True)
    return r


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="")
    ap.add_argument("--mode", default="Neon")
    ap.add_argument("--budget", type=int, default=600, help="seconds per task")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--serve", action="store_true", help="only serve the web pages (to look at them)")
    a = ap.parse_args()
    if a.list:
        for t in TASKS:
            print("%-9s %s  %s" % (t[0], t[1], t[2]))
        return
    if a.serve:
        pages.serve(PORT)
        while True:
            time.sleep(1)
            write(path("_serve_state.json"), json.dumps(pages.STATE, ensure_ascii=False))
    only = [x for x in a.only.split(",") if x]
    shutil.rmtree(WORK, ignore_errors=True)
    os.makedirs(WORK, exist_ok=True)
    pages.serve(PORT)
    out = os.path.join(ROOT, "state", "bench")
    os.makedirs(out, exist_ok=True)
    file = os.path.join(out, time.strftime("%Y%m%d-%H%M%S") + ".json")
    results = []
    for t in TASKS:
        if only and t[0] not in only:
            continue
        results.append(run_task(t, a.mode, a.budget))
        write(file, json.dumps({"mode": a.mode, "results": results}, ensure_ascii=False, indent=1))
    print("\n%d / %d passed, %d min in all. Details: %s" % (sum(r["passed"] for r in results), len(results),
                                                      sum(r["seconds"] for r in results) / 60, file))


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    main()
