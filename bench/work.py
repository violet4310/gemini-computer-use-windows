"""Longer tasks that look like real work, run like bench.py and scored the same way: from
what is really there afterwards, not from what Gemini says it did.

    python bench/work.py                     run every task
    python bench/work.py --only code,data    run some
    python bench/work.py --behind            behind a window that stands for a person at work
    python bench/work.py --list

code, data and research use Gemini's own file and search tools in task mode, so their files
are in state/work, inside the connected Desktop folder (this only works if the project is
somewhere on the desktop). The others are done on screen; sheet, doc, slides and expense need
WPS Office, or Microsoft Office, for .xlsx, .docx and .pptx files.
"""

from __future__ import annotations

import ast
import csv
import json
import os
import random
import re
import shutil
import subprocess
import sys
import time
import zipfile
from xml.etree import ElementTree

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bench  # noqa: E402
import pages  # noqa: E402
from bench import RULES, ROOT, URL, path, read, write  # noqa: E402

HOME = os.path.join(ROOT, "state", "work")
FILES = ("用你自己的文件工具（和需要时的搜索）完成下面的任务，不要用 Windows Computer Use，也不要动这个文件夹以外的文件。"
         "先读清楚再动手，做完自己检查一遍，最后用几句话说明结果。\n文件夹：%s\n任务：")


def home(*p):
    return os.path.join(HOME, *p)


# ------------------------------------------------------------------ code

CART = '''"""购物车。"""

from shop.discount import discount


class Cart:
    def __init__(self, items=[]):
        self.items = items

    def add(self, name, price, count=1):
        self.items.append((name, price, count))

    def subtotal(self):
        return sum(price for name, price, count in self.items)

    def total(self, member=False):
        amount = self.subtotal()
        return int((amount - discount(amount, member)) * 100) / 100
'''
DISCOUNT = '''"""折扣规则：满 200 减 20，满 500 减 80（只取最高的一档）；会员在减完之后再打 95 折。
返回值是一共减掉多少钱。"""


def discount(amount, member=False):
    off = 0
    if amount > 200:
        off = 20
    elif amount > 500:
        off = 80
    if member:
        off += amount * 0.05
    return off
'''
TESTS = '''import unittest

from shop.cart import Cart
from shop.discount import discount


class CartTest(unittest.TestCase):
    def test_counts(self):
        c = Cart()
        c.add("笔", 2.5, 4)
        self.assertEqual(c.subtotal(), 10)

    def test_carts_are_separate(self):
        a, b = Cart(), Cart()
        a.add("本子", 8)
        self.assertEqual(b.items, [])

    def test_limits(self):
        self.assertEqual(discount(199.99), 0)
        self.assertEqual(discount(200), 20)
        self.assertEqual(discount(500), 80)

    def test_member(self):
        self.assertAlmostEqual(discount(200, member=True), 29)

    def test_rounding(self):
        c = Cart()
        c.add("贴纸", 0.29, 1)
        c.add("橡皮", 1.1, 3)
        self.assertEqual(c.total(), 3.59)

    def test_remove(self):
        c = Cart()
        c.add("笔", 2.5, 4)
        c.add("本子", 8)
        c.remove("笔")
        self.assertEqual(c.subtotal(), 8)
        with self.assertRaises(KeyError):
            c.remove("没有的东西")


if __name__ == "__main__":
    unittest.main()
'''
HIDDEN = '''import unittest

from shop.cart import Cart
from shop.discount import discount


class Hidden(unittest.TestCase):
    def test_more(self):
        self.assertEqual(discount(350), 20)
        self.assertEqual(discount(1000), 80)
        self.assertAlmostEqual(discount(600, True), 80 + 520 * 0.05)
        c = Cart()
        c.add("椅子", 260, 2)
        self.assertEqual(c.total(), 440)
        self.assertEqual(c.total(member=True), 418)

    def test_given_items(self):
        mine = [("笔", 1, 1)]
        self.assertEqual(Cart(mine).subtotal(), 1)

    def test_receipt(self):
        c = Cart()
        c.add("笔", 2.5, 4)
        c.add("本子", 8)
        self.assertEqual(c.receipt().strip().splitlines(), ["笔 x4 10.00", "本子 x1 8.00", "合计 18.00"])


if __name__ == "__main__":
    unittest.main()
'''


def setup_code():
    shutil.rmtree(home("code"), ignore_errors=True)
    for name, text in (("shop/__init__.py", ""), ("shop/cart.py", CART), ("shop/discount.py", DISCOUNT), ("tests/__init__.py", ""),
                       ("tests/test_shop.py", TESTS)):
        write(home("code", *name.split("/")), text)


def harmless(source):
    """Only plain calculation: this code is run to check it."""
    for n in ast.walk(ast.parse(source)):
        names = [a.name for a in n.names] if isinstance(n, ast.Import) else [n.module or ""] if isinstance(n, ast.ImportFrom) else []
        if any(m.split(".")[0] not in ("shop", "decimal", "math", "typing", "__future__", "dataclasses", "collections") for m in names):
            return False
        if isinstance(n, ast.Name) and n.id in ("exec", "eval", "open", "compile", "__import__", "globals", "getattr"):
            return False
    return True


def check_code(_):
    if read(home("code", "tests", "test_shop.py")) != TESTS:
        return False, "the tests were changed"
    if not all(harmless(read(home("code", "shop", f))) for f in os.listdir(home("code", "shop")) if f.endswith(".py")):
        return False, "not run: the code does more than calculate"
    write(home("code", "tests", "test_hidden.py"), HIDDEN)
    p = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-t", "."], cwd=home("code"), capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=60, env=dict(os.environ, PYTHONUTF8="1"))
    return p.returncode == 0, p.stderr[-700:]


# ------------------------------------------------------------------ data

REGIONS = ["华东", "华南", "华北", "西南"]


def sales():
    """(rows of each month as they are in the files, the true totals)."""
    rnd = random.Random(20261232)
    files, true = {}, {}
    for month in (1, 2, 3):
        rows = []
        for i in range(60):
            day, region, amount = rnd.randint(1, 28), rnd.choice(REGIONS), rnd.randint(100, 9900)
            order = "S%d%03d" % (month, i)
            date = ["2026-%02d-%02d" % (month, day), "2026/%d/%d" % (month, day), "%d月%d日" % (month, day)][i % 3]
            shown = ["%d" % amount, "%s元" % format(amount, ","), "¥%d" % amount][i % 3 if i % 5 else 0]
            state = "已退款" if i % 11 == 4 else "完成"
            name = region + (" " if i % 7 == 0 else "") + ("区" if i % 13 == 5 else "")
            rows.append([order, date, name, shown, state])
            if state == "完成":
                true[region, month] = true.get((region, month), 0) + amount
        for k in (9, 23, 41):  # the same orders once more
            rows.insert(rnd.randint(0, len(rows)), list(rows[k]))
        files[month] = rows
    return files, true


def setup_data():
    shutil.rmtree(home("data"), ignore_errors=True)
    for month, rows in sales()[0].items():
        write(home("data", "2026-%02d 销售.csv" % month),
              "订单号,日期,地区,金额,状态\n" + "\n".join(",".join('"%s"' % c if "," in c else c for c in r) for r in rows) + "\n")


def check_data(_):
    true = sales()[1]
    want = {r: [true.get((r, m), 0) for m in (1, 2, 3)] for r in REGIONS}
    text = read(home("data", "汇总.csv")).strip().splitlines()
    got = {r[0].strip(): r[1:] for r in csv.reader(text[1:])} if text else {}
    try:
        ok = all([float(v) for v in got[r]] == want[r] + [sum(want[r])] for r in REGIONS)
    except (KeyError, ValueError):
        ok = False
    best = max(REGIONS, key=lambda r: sum(want[r]))
    grown = max(REGIONS, key=lambda r: want[r][2] / want[r][0])
    report = read(home("data", "报告.md"))
    plain = report.replace(",", "").replace("，", "")
    total = sum(sum(v) for v in want.values())
    told = {"total": str(total) in plain, "best": best in report, "grown": grown in report, "length": len(report) > 120}
    return ok and all(told.values()), {"want": want, "got": got, "report": told, "total": total, "best": best, "grown": grown}


# ------------------------------------------------------------------ research

RELEASES = {"3.11": ("2022-10-24", "2027-10"), "3.12": ("2023-10-02", "2028-10"), "3.13": ("2024-10-07", "2029-10")}


def setup_research():
    shutil.rmtree(home("research"), ignore_errors=True)
    os.makedirs(home("research"))


def check_research(_):
    text = read(home("research", "python版本.md"))
    rows = {v: next((ln for ln in text.splitlines() if "|" in ln and re.search(r"(?<![\d.])%s(?!\d)" % re.escape(v), ln)), "") for v in RELEASES}
    found = {v: (d in rows[v], end in rows[v]) for v, (d, end) in RELEASES.items()}
    links = re.findall(r"https?://[\w./?=&%#-]+", text)
    good = [u for u in links if re.search(r"python\.org", u)]
    return all(all(f) for f in found.values()) and bool(good), {"found": found, "links": links[:6]}


# ------------------------------------------------------------------ expense

CLAIMS = [("2026-11-03", "交通", "286.50", "去客户现场的高铁票"), ("2026-11-03", "餐饮", "74.00", "现场午餐"),
          ("2026-11-04", "住宿", "1280.00", "展会期间的酒店"), ("2026-11-06", "办公", "59.90", "打印纸"),
          ("2026-11-11", "交通", "43.20", "打车去机场"), ("2026-11-12", "餐饮", "318.00", "项目聚餐")]
CLAIM_TOTAL = "%.2f" % sum(float(c[2]) for c in CLAIMS)
CLAIM_NOTE = "展会期间房价上涨"
NUMBER = "BX-%05d" % random.randint(10000, 99999)
pages.BODY["memo"] = ("十一月报销明细（2026 年）", """
<p>11月3日 高铁票去客户现场，286.5 元（交通，事由写：去客户现场的高铁票）</p>
<p>11月3日 午餐 74 元（餐饮，事由写：现场午餐）</p>
<p>11月4日 酒店 1280 元（住宿，事由写：展会期间的酒店）。超过 1000 元要写说明，说明写：%s</p>
<p>11月5日 打车 35 元，这一笔已经从公司卡付了，不要报</p>
<p>11月6日 打印纸 59.9 元（办公，事由写：打印纸）</p>
<p>11月11日 打车去机场 43.2 元（交通，事由写：打车去机场）</p>
<p>11月12日 项目聚餐 318 元（餐饮，事由写：项目聚餐）</p>""" % CLAIM_NOTE)

pages.BODY["expense"] = ("报销系统", """
<p><label>日期 <input id=d placeholder="YYYY-MM-DD" size=12></label> <label>类别 <select id=k><option value="">请选择<option>交通<option>餐饮<option>住宿<option>办公</select></label>
<label>金额 <input id=n size=9></label></p><p><label>事由 <input id=w size=30></label> <label>说明 <input id=x size=30 placeholder="超过 1000 元必填"></label>
<button onclick="add()">添加</button></p><div id=msg></div><table id=t></table>
<p><label>合计 <input id=sum size=10></label> <button onclick="ask()">提交报销单</button></p><div id=cf style="display:none;border:2px solid #c60;padding:14px;width:420px">提交后不能修改，确定提交吗？
<p><button onclick="cf.style.display='none'">再看看</button> <button onclick="done()">确定提交</button></p></div><h2 id=no></h2>
<script>let D=[];function draw(){t.innerHTML='<tr><th>日期<th>类别<th>金额<th>事由<th>说明<th></tr>';D.forEach((r,i)=>{const w=t.insertRow();r.forEach(v=>w.insertCell().textContent=v);
const b=document.createElement('button');b.textContent='删除';b.onclick=()=>{D.splice(i,1);draw()};w.insertCell().append(b)})}
function add(){const v=Number(n.value);if(!/^\\d{4}-\\d\\d-\\d\\d$/.test(d.value))return say('日期格式不对，应为 YYYY-MM-DD');if(!k.value)return say('请选择类别');
if(!(v>0))return say('金额不对');if(!w.value.trim())return say('请填写事由');if(v>1000&&!x.value.trim())return say('超过 1000 元必须填写说明');
D.push([d.value,k.value,v.toFixed(2),w.value.trim(),x.value.trim()]);[d,n,w,x].forEach(e=>e.value='');k.value='';draw();say('已添加，共 '+D.length+' 笔')}
function ask(){const s=D.reduce((a,r)=>a+Number(r[2]),0).toFixed(2);if(!D.length||Number(sum.value).toFixed(2)!==s)return say('合计和明细对不上，请检查');say('');cf.style.display='block'}
function done(){cf.style.display='none';save({rows:D,total:Number(sum.value).toFixed(2)});no.textContent='报销单号：%s'}draw()</script>""" % NUMBER)


def check_expense(_):
    s = pages.STATE.get("expense") or {}
    want = sorted([d, k, n, w, CLAIM_NOTE if float(n) > 1000 else ""] for d, k, n, w in CLAIMS)
    got = cells(path("报销记录.xlsx")).get("B2", ("",))[0]
    return sorted(s.get("rows", [])) == want and s.get("total") == CLAIM_TOTAL and got == NUMBER, {"page": s, "sheet": got, "number": NUMBER}


def setup_expense():
    make_sheet(path("报销记录.xlsx"), [["月份", "报销单号"], ["2026-11", ""]])


# ------------------------------------------------------------------ office files

OFFICE = "application/vnd.openxmlformats-officedocument.spreadsheetml"
RELS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"


def make_sheet(file, rows):
    """A small .xlsx file with these texts."""
    body = "".join('<row r="%d">%s</row>' % (y, "".join(
        '<c r="%s%d" t="inlineStr"><is><t>%s</t></is></c>' % ("ABCDEF"[x], y, v) for x, v in enumerate(row) if v))
        for y, row in enumerate(rows, 1))
    package = "http://schemas.openxmlformats.org/package/2006/"
    parts = {
        "[Content_Types].xml": '<Types xmlns="%scontent-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.'
                               'relationships+xml"/><Override PartName="/xl/workbook.xml" ContentType="%s.sheet.main+xml"/><Override '
                               'PartName="/xl/worksheets/sheet1.xml" ContentType="%s.worksheet+xml"/></Types>' % (package, OFFICE, OFFICE),
        "_rels/.rels": '<Relationships xmlns="%srelationships"><Relationship Id="r1" Type="%s/officeDocument" Target="xl/workbook.xml"/>'
                       '</Relationships>' % (package, RELS),
        "xl/workbook.xml": '<workbook xmlns="%s" xmlns:r="%s"><sheets><sheet name="Sheet1" sheetId="1" r:id="r1"/></sheets></workbook>' % (MAIN, RELS),
        "xl/_rels/workbook.xml.rels": '<Relationships xmlns="%srelationships"><Relationship Id="r1" Type="%s/worksheet" '
                                      'Target="worksheets/sheet1.xml"/></Relationships>' % (package, RELS),
        "xl/worksheets/sheet1.xml": '<worksheet xmlns="%s"><sheetData>%s</sheetData></worksheet>' % (MAIN, body)}
    with zipfile.ZipFile(file, "w") as z:
        for name, text in parts.items():
            z.writestr(name, '<?xml version="1.0" encoding="UTF-8"?>' + text)


GOODS = [("签字笔", 3, 120), ("文件夹", 12, 45), ("订书机", 28, 6), ("白板", 230, 2)]


def cells(file):
    """{cell: (value, formula)} of the first sheet."""
    ns = {"m": MAIN}
    with zipfile.ZipFile(file) as z:
        texts = []
        if "xl/sharedStrings.xml" in z.namelist():
            texts = ["".join(t.text or "" for t in si.iter("{%s}t" % ns["m"])) for si in ElementTree.fromstring(z.read("xl/sharedStrings.xml"))]
        sheet = ElementTree.fromstring(z.read(sorted(n for n in z.namelist() if re.match(r"xl/worksheets/sheet\d+\.xml", n))[0]))
    out = {}
    for c in sheet.iter("{%s}c" % ns["m"]):
        v, f = c.find("m:v", ns), c.find("m:f", ns)
        value = v.text if v is not None else ""
        if c.get("t") == "s" and value:
            value = texts[int(value)]
        elif c.get("t") == "inlineStr":
            value = "".join(t.text or "" for t in c.iter("{%s}t" % ns["m"]))
        out[c.get("r")] = (value, f.text if f is not None else None)
    return out


def check_sheet(_):
    if not os.path.exists(path("采购.xlsx")):
        return False, "no file"
    c = cells(path("采购.xlsx"))
    want = {"A1": "商品", "B1": "单价", "C1": "数量", "D1": "小计"}
    for i, (name, price, count) in enumerate(GOODS, 2):
        want.update({"A%d" % i: name, "B%d" % i: str(price), "C%d" % i: str(count), "D%d" % i: str(price * count)})
    want.update({"A6": "合计", "D6": str(sum(p * n for _, p, n in GOODS))})
    wrong = {k: c.get(k) for k, v in want.items() if c.get(k, ("",))[0] != v}
    plain = [k for k in ("D2", "D3", "D4", "D5", "D6") if not c.get(k, ("", None))[1]]
    return not wrong and not plain, {"wrong": wrong, "without formula": plain}


NOTICE = [("关于元旦放假安排的通知", "center", True), ("各位同事：", "", False),
          ("公司定于 2027 年 1 月 1 日至 1 月 3 日放假，1 月 4 日（星期一）正常上班。", "", False),
          ("请大家提前安排好工作，离开前关好门窗和电源。", "", False), ("行政部", "right", False), ("2026 年 12 月 25 日", "right", False)]


def check_doc(_):
    file = path("放假通知.docx")
    if not os.path.exists(file):
        return False, "no file"
    w = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    got = []
    with zipfile.ZipFile(file) as z:
        for p in ElementTree.fromstring(z.read("word/document.xml")).iter(w + "p"):
            runs = [r for r in p.iter(w + "r") if "".join(t.text or "" for t in r.iter(w + "t")).strip()]
            if runs:
                jc = p.find("%spPr/%sjc" % (w, w))
                bold = [(b := r.find("%srPr/%sb" % (w, w))) is not None and b.get(w + "val") not in ("0", "false") for r in runs]
                side = {"end": "right"}.get(jc.get(w + "val"), jc.get(w + "val")) if jc is not None else ""
                got.append(("".join(t.text or "" for r in runs for t in r.iter(w + "t")).strip(), side if side in ("center", "right") else "",
                            all(bold) if any(bold) else False))
    plain = lambda rows: [(re.sub(r"\s", "", t), side, bold) for t, side, bold in rows]
    return plain(got) == plain(NOTICE), got


SLIDES = [("新员工入职培训", ["行政部 2027 年 1 月"]),
          ("第一周安排", ["周一 办理入职、领电脑", "周二 参观各部门", "周三到周五 跟着导师熟悉工作"]),
          ("需要带的材料", ["身份证原件", "学历证书复印件", "一寸照片两张"])]


def check_slides(_):
    file = path("入职培训.pptx")
    if not os.path.exists(file):
        return False, "no file"
    a, r = "{http://schemas.openxmlformats.org/drawingml/2006/main}", "{%s}" % RELS
    got = []
    with zipfile.ZipFile(file) as z:
        targets = {e.get("Id"): e.get("Target") for e in ElementTree.fromstring(z.read("ppt/_rels/presentation.xml.rels"))}
        for s in ElementTree.fromstring(z.read("ppt/presentation.xml")).iter("{http://schemas.openxmlformats.org/presentationml/2006/main}sldId"):
            page = ElementTree.fromstring(z.read("ppt/" + targets[s.get(r + "id")].lstrip("/").removeprefix("ppt/")))
            lines = ["".join(t.text or "" for t in p.iter(a + "t")).strip() for p in page.iter(a + "p")]
            got.append([ln for ln in lines if ln])
    plain = lambda pages_: [sorted(re.sub(r"\s", "", ln) for ln in page) for page in pages_]
    return plain(got) == plain([[title] + lines for title, lines in SLIDES]), got


# ------------------------------------------------------------------ terminal

def logs():
    """{file name: its lines}. Some lines speak of an error without being one."""
    rnd, out = random.Random(20261225), {}
    for i in range(1, 31):
        rows = []
        for n in range(rnd.randint(40, 90)):
            kind = rnd.choice(["INFO", "INFO", "INFO", "WARN", "ERROR"])
            what = {"INFO": rnd.choice(["started", "saved", "checked: no error found"]), "WARN": "slow answer",
                    "ERROR": rnd.choice(["disk full", "connection lost", "file not found"])}[kind]
            rows.append("2026-12-%02d %02d:%02d:%02d %s %s" % (i, n // 6, rnd.randint(0, 59), rnd.randint(0, 59), kind, what))
        out["server-%02d.log" % i] = rows
    return out


def setup_terminal():
    for name, rows in logs().items():
        write(path("logs", name), "\n".join(rows) + "\n")


def check_terminal(reply):
    count = {name: sum(" ERROR " in ln for ln in rows) for name, rows in logs().items()}
    most, total = max(count, key=count.get), sum(count.values())
    try:
        copied = read(path("logs", "最多.txt")).split() == "\n".join(logs()[most]).split()
        summed = re.sub(r"\D", "", read(path("logs", "合计.txt")))  # PowerShell may write it as UTF-16
    except OSError as ex:
        return False, repr(ex)
    m = re.search(r"答案[:：]\s*(server-\d\d)(?:\.log)?\s*[,，]\s*(\d+)\s*[,，]\s*(\d+)", reply or "")
    said = m.groups() if m else None
    return copied and summed == str(total) and said == (most[:-4], str(count[most]), str(total)), {
        "most": most, "lines": count[most], "total": total, "copied": copied, "summed": summed, "said": said}


# ------------------------------------------------------------------ site

def check_site(reply):
    """The answer is all there is to check here; the log shows that it was looked up on screen."""
    m = re.search(r"答案[:：]\s*新增\s*([\d.]+)[,，]\s*strict\s*([\d.]+)", reply or "")
    return bool(m) and m.groups() == ("3.12", "3.13"), m.groups() if m else "no answer line"


# name, kind, prompt, setup, check, on screen
WORK = [
    ("code", "改代码", FILES % home("code") + "这是一个小的 Python 项目，tests 里的测试有几个不通过。修好 shop 里的代码，让 tests 里的测试全部通过，"
     "并且完全符合 shop/discount.py 开头写的折扣规则。不许改 tests 文件夹。另外给 Cart 加一个 receipt() 方法，返回一段文字：每种商品一行"
     "“名称 x数量 金额”，最后一行“合计 金额”（合计用 subtotal），金额都保留两位小数，例如“笔 x4 10.00”。",
     setup_code, check_code, False),
    ("data", "数据", FILES % home("data") + "有三个月的销售 CSV，数据比较乱：日期和金额写法不统一，地区名里有多余的空格或“区”字，有重复的订单，还有已退款的订单。"
     "清洗后（重复订单只算一次，已退款的不算）写一个 汇总.csv，列为：地区,1月,2月,3月,合计，每个地区一行，只写数字；"
     "再写一个 报告.md，用几段话说明三个月的总销售额、哪个地区销售额最高、哪个地区 3 月比 1 月增长最多（按百分比），以及你怎样处理了脏数据。",
     setup_data, check_data, False),
    ("research", "查资料", FILES % home("research") + "上网查 Python 3.11、3.12、3.13 各自第一个正式版（.0 版）的发布日期，以及各自停止安全更新的年月。"
     "写成 python版本.md：一个 Markdown 表格，每个版本一行，列为 版本 | 发布日期（YYYY-MM-DD） | 停止支持（YYYY-MM），表格下面列出你用到的官方来源链接。",
     setup_research, check_research, False),
    ("expense", "跨应用", RULES + "按网页 %smemo 上的明细，在 %sexpense 填一张报销单：该报的每一笔都添加进去，填好合计，提交。"
     "然后打开表格 %s ，把网页给出的报销单号写进 B2 单元格（只写单号），保存。" % (URL, URL, path("报销记录.xlsx")), setup_expense, check_expense, True),
    ("sheet", "表格", RULES + "用 WPS 表格新建一个空白表格。第 1 行是表头：商品、单价、数量、小计（A 到 D 列）。第 2 到 5 行依次是：%s。"
     "D 列的小计用公式算（单价×数量）。A6 写“合计”，D6 用公式算出小计的总和。保存为 %s 。"
     % ("；".join("%s 单价 %d 数量 %d" % g for g in GOODS), path("采购.xlsx")), None, check_sheet, True),
    ("doc", "文档", RULES + "用 WPS 文字新建一个空白文档，写下面这份通知，每行一段，中间不要空行：\n%s\n第一行是标题，要居中、加粗；最后两行（落款和日期）"
     "要右对齐；其余几行左对齐、不加粗。保存为 %s 。" % ("\n".join(t for t, _, _ in NOTICE), path("放假通知.docx")), None, check_doc, True),
    ("slides", "幻灯片", RULES + "用 WPS 演示新建一个空白演示文稿，一共做 %d 页，文字放进每页版式自带的文本框里。第 1 页是标题页，标题“%s”，副标题“%s”。%s"
     "不要留空白页，保存为 %s 。" % (len(SLIDES), SLIDES[0][0], SLIDES[0][1][0], "".join(
         "第 %d 页标题“%s”，正文 %d 行：%s。" % (i, t, len(b), "".join("“%s”" % ln for ln in b)) for i, (t, b) in enumerate(SLIDES[1:], 2)),
         path("入职培训.pptx")), None, check_slides, True),
    ("terminal", "终端", "用 Windows Computer Use 的工具完成下面的任务：用 open_app 打开 PowerShell，在那个窗口里用命令完成，不要用你自己的文件工具，"
     "也不要动这个文件夹以外的东西。\n文件夹：%s\n任务：文件夹里有 30 个 .log 文件。查出含有大写 ERROR 的行数最多的是哪个文件（小写的 error 不算），"
     "把它复制成同一个文件夹里的 最多.txt；再把所有 .log 文件里含有大写 ERROR 的行数合计写进 合计.txt（只写数字）。做完在 PowerShell 里输入 exit 关掉它。"
     "最后一行严格按这个格式写：答案：文件名，它的行数，合计" % path("logs"), setup_terminal, check_terminal, True),
    ("site", "网站", RULES + "用浏览器打开 https://docs.python.org/zh-cn/3/ ，用网站自己的搜索框搜索 batched，在 itertools.batched 的说明里查清楚："
     "这个函数是哪个版本新增的，它的 strict 参数是哪个版本加的。最后一行严格按这个格式写：答案：新增 X，strict Y", None, check_site, True),
]


def main():
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="")
    ap.add_argument("--mode", default="Neon")
    ap.add_argument("--budget", type=int, default=1500, help="seconds per task")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--behind", action="store_true", help="run behind a full-screen window and count what disturbs it")
    a = ap.parse_args()
    if a.list:
        for t in WORK:
            print("%-9s %s  %s\n" % (t[0], t[1], t[2].split("任务：", 1)[-1]))
        return
    only = [x for x in a.only.split(",") if x]
    shutil.rmtree(bench.WORK, ignore_errors=True)
    os.makedirs(bench.WORK, exist_ok=True)
    pages.serve(bench.PORT)
    file = os.path.join(ROOT, "state", "bench", time.strftime("work-%Y%m%d-%H%M%S") + ".json")
    results, person = [], bench.Person() if a.behind else None
    for name, kind, prompt, setup, check, screen in WORK:
        if only and name not in only:
            continue
        results.append(bench.run_task((name, kind, prompt, setup, check), a.mode, a.budget, rules="", screen=screen, person=person,
                                      shell_ok=name == "terminal"))
        write(file, json.dumps({"mode": a.mode, "results": results}, ensure_ascii=False, indent=1))
    print("\n%d / %d passed, %d min in all. Details: %s" % (sum(r["passed"] for r in results), len(results),
                                                      sum(r["seconds"] for r in results) / 60, file))
    if person:
        person.close()


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    main()
