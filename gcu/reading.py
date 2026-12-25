"""Help the text recognition of Windows along.

It leaves out short words that stand alone (a button, a cell, a column title): about one label in
six. So the places that look like text and were not read are cut out, put side by side into lines
and read again. It also makes a few mistakes that can be told from their look alone, such as one
Chinese character read as its two halves; those are put right."""

from __future__ import annotations

import re
import unicodedata

from PIL import Image, ImageChops, ImageFilter

Box = tuple[int, int, int, int]

# ------------------------------------------------------------ finding places that look like text

_EDGE = ImageFilter.Kernel((3, 3), (-1, -1, -1, -1, 8, -1, -1, -1, -1), scale=1, offset=0)
MOST_RUNS, MOST_PLACES = 90000, 1000  # more than that is a photo, not text


def _without_lines(mask: Image.Image, longest: int = 34) -> Image.Image:
    """Wipe out the straight lines of borders and tables. No letter has one that long."""
    for _ in range(2):  # across, then down
        w, h = mask.size
        data = bytearray(mask.tobytes())
        for y in range(h):
            for m in re.finditer(rb"\xff{%d,}" % longest, bytes(data[y * w:(y + 1) * w])):
                data[y * w + m.start():y * w + m.end()] = bytes(m.end() - m.start())
        mask = Image.frombytes("L", (w, h), bytes(data)).transpose(Image.Transpose.TRANSPOSE)
    return mask


def _ink(img: Image.Image) -> Image.Image:
    """White where the brightness changes sharply, on light as well as on dark ground."""
    grey = img.convert("L")
    edges = ImageChops.lighter(grey.filter(_EDGE), ImageChops.invert(grey).filter(_EDGE))
    return _without_lines(edges.point(lambda v: 255 if v > 70 else 0))


def _groups(mask: Image.Image, across: int = 9, down: int = 3) -> list[Box]:
    """The boxes around pieces of ink that are at most this far apart."""
    w, h = mask.size
    data, parent, box, recent = mask.tobytes(), [], [], []
    if data.count(b"\x00\xff") > MOST_RUNS:
        return []

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    find = re.compile(rb"\xff(?:\x00{0,%d}\xff)*" % across).finditer
    for y in range(h):
        runs = []
        for m in find(data, y * w, (y + 1) * w):
            left, right, n = m.start() - y * w, m.end() - y * w, len(parent)
            parent.append(n)
            box.append((left, y, right, y + 1))
            for _, above in recent:
                for a, b, k in above:
                    if a > right + 1:
                        break
                    if b >= left - 1:
                        r, s = root(n), root(k)
                        parent[max(r, s)] = min(r, s)
            runs.append((left, right, n))
        recent = [r for r in recent if y - r[0] < down] + ([(y, runs)] if runs else [])
    groups: dict[int, list[int]] = {}
    for i, (l, t, r, b) in enumerate(box):
        g = groups.setdefault(root(i), [l, t, r, b])
        g[:] = min(g[0], l), min(g[1], t), max(g[2], r), max(g[3], b)
    return [tuple(g) for g in groups.values()]


def _joined(boxes: list[Box]) -> list[Box]:
    """Put the pieces of one word or line together that are close to each other."""
    found: list[list[int]] = []
    for l, t, r, b in sorted(boxes):
        for f in reversed(found[-60:]):
            low, high = min(b - t, f[3] - f[1]), max(b - t, f[3] - f[1])
            shared, whole = min(b, f[3]) - max(t, f[1]), max(b, f[3]) - min(t, f[1])
            beside = shared >= 0.5 * low and whole <= 1.6 * high
            if l - f[2] <= 9 and (beside or l <= f[2] and shared > -4 and whole <= 26):
                f[:] = min(f[0], l), min(f[1], t), max(f[2], r), max(f[3], b)
                break
        else:
            found.append([l, t, r, b])
    return [tuple(f) for f in found]


def left_out(img: Image.Image, words: list[Box]) -> list[Box]:
    """The places that look like text but hold none of the words that were read."""
    found = []
    for l, t, r, b in _joined(_groups(_ink(img))):
        w, h = r - l, b - t
        if not (6 <= h <= 60 and 3 <= w <= 900) or w < 6 and h < 8:
            continue
        read = sum(max(0, min(r, c) - max(l, a)) for a, e, c, d in words if min(b, d) - max(t, e) >= 0.4 * min(h, d - e))
        if read < 0.3 * w:
            found.append((l, t, r, b))
    return found if len(found) <= MOST_PLACES else []


def put_together(img: Image.Image, places: list[Box], by_line: bool):
    """A picture with these places side by side in lines, and where each of them is in it:
    (place, its box in the new picture, how much it was enlarged). What is read depends a little
    on the neighbours, so there are two orders."""
    width, edge, x, y, tall, where = 2400, 3, 20, 20, 0, []
    for l, t, r, b in sorted(places, key=lambda p: ((p[3] - p[1]) // 6, p[1] // 12 * by_line, p[0])):
        scale = 2.0 if b - t <= 24 else 1.5 if b - t <= 36 else 1.0
        w, h = round((r - l + 2 * edge) * scale), round((b - t + 2 * edge) * scale)
        if x + w > width:
            x, y, tall = 20, y + tall + 18, 0
        where.append(((l, t, r, b), (x, y, x + w, y + h), scale))
        x, tall = x + w + round(8 * scale), max(tall, h)
    sheet = Image.new("RGB", (width + 20, y + tall + 20), img.getpixel((min(3, img.width - 1), img.height // 2)))
    for (l, t, r, b), (x1, y1, x2, y2), _ in where:
        part = img.crop((l - edge, t - edge, r + edge, b + edge))
        sheet.paste(part.resize((x2 - x1, y2 - y1), Image.Resampling.LANCZOS), (x1, y1))
    return sheet, where


def back_in_place(words: list[tuple[str, Box]], where) -> list[tuple[Box, list[tuple[str, Box]]]]:
    """The words read in that picture, by place, with their boxes in the original one."""
    found = []
    for place, (x1, y1, x2, y2), scale in where:
        own = []
        for text, (l, t, r, b) in words:
            if x1 <= (l + r) / 2 <= x2 and y1 <= (t + b) / 2 <= y2:
                dx, dy = place[0] - 3 - x1 / scale, place[1] - 3 - y1 / scale
                own.append((text, (int(l / scale + dx), int(t / scale + dy), int(r / scale + dx), int(b / scale + dy))))
        if own:
            found.append((place, sorted(own, key=lambda w: w[1][0])))
    return found


# What little pictures (arrows, boxes, lines) are taken for.
_SIGNS = set("囗口丷〇丨厶冂凵匚彡亠乂丿乛丶卩廴辶讠亻扌氵冫阝亅忄纟钅饣犭")


def is_sign(text: str) -> bool:
    return not {c for c in text if c.isalnum()} - _SIGNS


def without_signs(text: str) -> str:
    """The text without what a tick box or an icon next to it was taken for."""
    return "".join(c for c in text if c not in _SIGNS)


# ------------------------------------------------------------ putting mistakes right

# Halves that never stand alone, each with: the other half, the whole character, ...
_HALVES = {
    "讠": "丁订十计人认义议己记寸讨上让川训仑论午许方访只识正证平评吾语舌话兑说青请果课周调司词式试寺诗殳设成诚羊详吴误射谢卖读"
         "炎谈隹谁秀诱宜谊某谋普谱井讲斥诉乍诈京谅皆谐若诺者诸荒谎风讽化讹亥该",
    "亻": "牛件也他门们尔你壬任介价本体立位言信木休十什乍作吏使氐低主住专传弋代寸付更便呆保共供旦但半伴白伯司伺以似故做直值亭停"
         "建健象像俞偷扁偏到倒昔借右佑左佐尤优圭佳列例谷俗寺侍则侧乙亿中仲义仪方仿分份仑伦足促需儒佥俭士仕山仙多侈咅倍",
    "扌": "丁打安按是提奂换支技妾接非排寺持空控斤折立拉兆挑皮披巴把包抱石拓白拍合拾共拱旨指苗描叟搜罢摆番播喿操般搬口扣少抄召招"
         "由抽尤扰戈找广扩甫捕爰援奉捧居据屈掘受授隹推卓掉昔措京掠高搞童撞散撒佥捡仑抡仓抢夹挟止扯甲押末抹发拨主拄",
    "氵": "去法主注每海又汉青清舌活则测工江可河肖消酉酒先洗由油永泳包泡皮波台治羊洋戋浅胡湖夜液炎淡罙深尚淌显湿曷渴度渡良浪谷浴"
         "原源益溢丁汀气汽立泣干汗少沙殳没同洞各洛州洲农浓寿涛带滞票漂曼漫朝潮敫激林淋弟涕",
    "钅": "失铁十针丁钉同铜艮银竟镜令铃昔错肖销巨钜勾钩月钥建键冈钢中钟帛锦",
    "纟": "工红己纪吉结及级合给充统从纵且组田细冬终色绝戋线录绿隹维周绸宗综扁编内纳少纱屯纯方纺分纷只织勺约召绍帝缔责绩卖续宿缩文纹",
    "忄": "生性夬快亡忙白怕圣怪青情贯惯董懂每悔曼慢隹惟俞愉艮恨合恰台怡不怀",
    "饣": "反饭欠饮官馆包饱交饺并饼",
    "犭": "句狗苗猫虫独侯猴者猪王狂良狼艮狠师狮",
    "冫": "夬决欠次令冷东冻隹准京凉咸减",
}
_WHOLE = {half + p[i]: p[i + 1] for half, p in _HALVES.items() for i in range(0, len(p), 2)} | {"弓长": "张"}
_SPLIT = re.compile("|".join(_WHOLE))
_WIDE = "（）［］｛｝，．：；％＋－＝／＼＃＄＆＊＠！？＜＞０１２３４５６７８９"
_RUN = re.compile("[%s]+" % re.escape(_WIDE))
_HAN = re.compile("[\u4e00-\u9fff]")


def mend(text: str) -> str:
    """Characters read as two halves, and wide signs among Latin letters and digits."""
    def narrow(m) -> str:
        before, after = text[m.start() - 1:m.start()], text[m.end():m.end() + 1]
        chinese = (not before or _HAN.match(before)) and (not after or _HAN.match(after))
        return m.group() if chinese else unicodedata.normalize("NFKC", m.group())

    text = _SPLIT.sub(lambda m: _WHOLE[m.group()], text)
    text = re.sub("(?<=[A-Za-z])℃(?=[a-z])", ".c", text)
    text = re.sub("(?<=[0-9])[一·](?=[0-9])", "-", text)
    text = re.sub("(?<![脱窠石杵研磨茶])臼(?!齿)", "白", text)  # a blank document is far more common than a mortar
    return _RUN.sub(narrow, text)


def mend_words(words: list[tuple[str, Box]]) -> list[tuple[str, Box]]:
    """The same for single words: two halves often come as two of them."""
    found: list[tuple[str, Box]] = []
    for text, box in words:
        if found and found[-1][0] + text in _WHOLE:
            half, (l, t, r, b) = found.pop()
            text, box = _WHOLE[half + text], (min(l, box[0]), min(t, box[1]), max(r, box[2]), max(b, box[3]))
        found.append((_SPLIT.sub(lambda m: _WHOLE[m.group()], text), box))
    return found


def by_letter(line: str, box: Box, words: list[tuple[str, Box]] = ()) -> list[tuple[str, Box]]:
    """Each letter of a line whose text is known, with its place. The words that were recognized
    there tell where some of the letters are; the others lie evenly in between."""
    l, t, r, b = box
    cells = [0]
    for c in line:
        cells.append(cells[-1] + (2 if unicodedata.east_asian_width(c) in "WF" else 1))
    letters = [(a, k) for k, c in enumerate(line) for a in alike(c)]
    plain, at, known = "".join(a for a, _ in letters), 0, {0: l, len(line): r}
    for text, (left, _, right, _) in words:
        own = alike(text)
        k = plain.find(own, at) if len(own) > 1 else -1
        if k >= 0 and abs(l + (r - l) * cells[letters[k][1]] / cells[-1] - left) < (r - l) * 0.15 + 20:
            at = k + len(own)
            known[letters[k][1]], known[letters[at - 1][1] + 1] = left, right
    out, marks = [], sorted(known.items())
    for (a, x), (z, y) in zip(marks, marks[1:]):
        for k in range(a, z):
            p, q = (round(x + (y - x) * (cells[i] - cells[a]) / (cells[z] - cells[a])) for i in (k, k + 1))
            if line[k].strip():
                out.append((line[k], (p, t, max(q, p + 1), b)))
    return out


_ALIKE = str.maketrans({"i": "l", "1": "l", "|": "l", "丨": "l", "0": "o", "〇": "o", "ø": "o", "×": "x",
                        "臼": "白", "曰": "日", "己": "已", "巳": "已", "入": "人", "末": "未", "囗": "口"})


def alike(text: str) -> str:
    """The same for texts that the recognition easily takes for one another: l and 1, O and 0,
    已 and 己, and all punctuation."""
    return re.sub(r"[\W_一]", "", unicodedata.normalize("NFKC", text).lower().translate(_ALIKE))
