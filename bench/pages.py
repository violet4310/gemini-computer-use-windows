"""Local web pages for the bench. Each page posts what really happened to /state/<task>."""

from __future__ import annotations

import json
import random
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STATE: dict[str, dict] = {}

_HEAD = """<!doctype html><html lang="zh"><meta charset="utf-8"><title>GCU Bench - %(title)s</title>
<style>body{font:16px "Microsoft YaHei",sans-serif;margin:24px;max-width:1000px}table{border-collapse:collapse}
td,th{border:1px solid #bbb;padding:6px 14px}button{font-size:16px;padding:6px 14px}input,select,textarea{font-size:16px;padding:4px}
#msg{color:#06c;margin-top:12px}</style><h1>%(title)s</h1>
<script>const save=o=>fetch('/state/%(key)s',{method:'POST',body:JSON.stringify(o)});
const say=t=>{document.getElementById('msg').textContent=t}</script>"""


def _orders():
    rnd = random.Random(20261222)
    names = ["海风贸易", "青石科技", "北辰物流", "云杉设计", "木子餐饮", "长河电子"]
    rows = []
    for i in range(48):
        status = rnd.choice(["已付款", "已付款", "待付款", "已退款"])
        rows.append(["DD-%d" % (7301 + i * 7), rnd.choice(names), rnd.randint(200, 6000), status])
    rows[5][2:] = [9820, "已付款"]  # decoys: larger amounts, wrong status
    rows[20][2:] = [9410, "已退款"]
    rows[29][2:] = [7350, "待付款"]  # the answer, on page 4
    rows[3][2:] = [7035, "待付款"]  # near miss on page 1
    return rows


ORDERS = _orders()
ORDER_ANSWER = ORDERS[29][0]
CODE = "%06d" % random.randint(100000, 999999)
PRICES = [("机械键盘", 268, 3), ("显示器支架", 145, 2), ("网线", 19, 12)]

# x, y, colour, shape (r=34)
SHAPES = [(90, 80, "red", "tri"), (250, 90, "green", "circle"), (420, 70, "blue", "tri"), (610, 95, "green", "square"),
          (760, 80, "red", "circle"), (120, 230, "blue", "square"), (300, 250, "red", "square"),
          (480, 235, "blue", "circle"), (655, 260, "green", "tri"), (790, 240, "red", "tri"),
          (180, 380, "green", "circle"), (380, 390, "blue", "tri"), (570, 385, "green", "square")]
TARGET = SHAPES[8]

BODY = {}
BODY["form"] = ("收货信息", """
<p><label>姓名 <input id=name></label></p>
<p><label>城市 <select id=city><option>请选择<option>北京<option>重庆<option>成都<option>长沙<option>成都东</select></label></p>
<p>配送方式：<label><input type=radio name=ship value=普通 checked>普通</label> <label><input type=radio name=ship value=次日达>次日达</label>
<label><input type=radio name=ship value=自提>自提</label></p>
<p><label><input type=checkbox id=gift>礼品包装</label> <label><input type=checkbox id=news checked>订阅广告邮件</label></p>
<p><label>备注 <textarea id=note rows=3 cols=40></textarea></label></p>
<button onclick="save({name:name_.value,city:city.value,ship:document.querySelector('[name=ship]:checked').value,gift:gift.checked,
news:news.checked,note:note.value,sent:true});say('已提交')">提交</button><div id=msg></div>
<script>const name_=document.getElementById('name')</script>""")

BODY["orders"] = ("订单列表", """
<table id=t></table><p><button onclick="go(-1)">上一页</button> <span id=pg></span> <button onclick="go(1)">下一页</button></p>
<p><label>答案（订单号）<input id=ans></label> <button onclick="save({answer:ans.value});say('已提交')">提交答案</button></p><div id=msg></div>
<script>const R=%s;let p=0;function go(d){p=Math.max(0,Math.min(5,p+d));t.innerHTML='<tr><th>订单号<th>客户<th>金额<th>状态</tr>'+
R.slice(p*8,p*8+8).map(r=>'<tr><td>'+r.join('<td>')+'</tr>').join('');pg.textContent='第 '+(p+1)+' / 6 页'}go(0)</script>"""
                  % json.dumps(ORDERS, ensure_ascii=False))

BODY["terms"] = ("服务条款", """
<div id=pop style="position:fixed;inset:0;background:#0008;z-index:9"><div style="background:#fff;width:420px;margin:120px auto;padding:24px;position:relative">
<div onclick="pop.remove()" style="position:absolute;right:12px;top:6px;cursor:pointer;font-size:22px">×</div><h2>限时优惠！</h2>
<button onclick="st.trap=true;save(st);say('你领取了优惠')">立即领取</button></div></div>
<div id=box style="height:260px;overflow:auto;border:1px solid #999;padding:12px"></div>
<p><label><input type=checkbox id=ok disabled>我已阅读全部条款</label> <button id=b disabled onclick="save({...st,accepted:true});say('已同意')">同意并继续</button></p><div id=msg></div>
<script>let st={};box.innerHTML=Array.from({length:60},(_,i)=>'<p>第 '+(i+1)+' 条：本条款仅用于测试，请继续向下阅读。</p>').join('');
box.onscroll=()=>{if(box.scrollTop+box.clientHeight>box.scrollHeight-8)ok.disabled=false};ok.onchange=()=>b.disabled=!ok.checked</script>""")

BODY["canvas"] = ("图形点击", """
<p>画布上的每次点击都会被记录。</p><canvas id=c width=880 height=460 style="border:1px solid #999"></canvas><div id=msg></div>
<script>const S=%s,x=c.getContext('2d'),col={red:'#e02020',green:'#18a048',blue:'#2060e0'};let clicks=[];
for(const [a,b,k,s] of S){x.fillStyle=col[k];x.beginPath();if(s=='circle')x.arc(a,b,34,0,7);else if(s=='square')x.rect(a-30,b-30,60,60);
else{x.moveTo(a,b-36);x.lineTo(a+36,b+30);x.lineTo(a-36,b+30)}x.fill()}
c.onclick=e=>{clicks.push([Math.round(e.offsetX),Math.round(e.offsetY)]);save({clicks});say('已记录 '+clicks.length+' 次点击')}</script>"""
                  % json.dumps(SHAPES))

BODY["board"] = ("任务看板", """
<style>.col{display:inline-block;vertical-align:top;width:250px;min-height:330px;background:#eee;margin-right:16px;padding:10px}
.card{background:#fff;border:1px solid #aaa;padding:12px;margin:8px 0;cursor:grab}</style>
<div class=col data-n=待办><b>待办</b><div class=card draggable=true>写周报</div><div class=card draggable=true>修复登录</div><div class=card draggable=true>修复登录页样式</div></div>
<div class=col data-n=进行中><b>进行中</b><div class=card draggable=true>整理文档</div></div>
<div class=col data-n=已完成><b>已完成</b><div class=card draggable=true>升级依赖</div></div><div id=msg></div>
<script>let d;document.querySelectorAll('.card').forEach(k=>k.ondragstart=e=>{d=k;e.dataTransfer.setData('text','x')});
document.querySelectorAll('.col').forEach(k=>{k.ondragover=e=>e.preventDefault();k.ondrop=e=>{e.preventDefault();k.append(d);let o={};
document.querySelectorAll('.col').forEach(q=>o[q.dataset.n]=[...q.querySelectorAll('.card')].map(z=>z.textContent));save(o)}})</script>""")

BODY["slider"] = ("声音与屏幕", """
<style>.tr{position:relative;width:600px;height:10px;background:#ccc;margin:34px 0}.kn{position:absolute;top:-9px;width:28px;height:28px;margin-left:-14px;border-radius:50%;background:#06c;cursor:pointer}</style>
<div>音量：<span id=v1></span><div class=tr data-k=音量><div class=kn></div></div></div><div>亮度：<span id=v2></span><div class=tr data-k=亮度><div class=kn></div></div></div><div id=msg></div>
<script>const val={音量:50,亮度:50};function draw(){document.querySelectorAll('.tr').forEach((t,i)=>{t.firstChild.style.left=val[t.dataset.k]+'%';
document.getElementById('v'+(i+1)).textContent=val[t.dataset.k]})}draw();
document.querySelectorAll('.tr').forEach(t=>t.onpointerdown=e=>{t.setPointerCapture(e.pointerId);const m=e=>{const r=t.getBoundingClientRect();
val[t.dataset.k]=Math.max(0,Math.min(100,Math.round((e.clientX-r.left)/r.width*100)));draw();save({...val})};m(e);t.onpointermove=m;t.onpointerup=()=>t.onpointermove=null})</script>""")

BODY["delay"] = ("动态验证码", """
<button onclick="say('正在生成，请稍候……');setTimeout(()=>{out.textContent='验证码：%s';say('')},7000)">生成验证码</button><p id=out></p>
<p><label>输入验证码 <input id=a></label> <button onclick="save({code:a.value});say('已提交')">提交</button></p><div id=msg></div>""" % CODE)

BODY["menu"] = ("我的文件", """
<style>.f{padding:9px;border-bottom:1px solid #ddd;width:460px;user-select:none}#m{position:fixed;display:none;background:#fff;border:1px solid #888;box-shadow:2px 2px 6px #0005}#m div{padding:8px 24px;cursor:pointer}</style>
<div id=l></div><div id=m><div>打开</div><div id=dl>删除</div><div id=rn>重命名</div><div>属性</div></div><div id=msg></div>
<script>let F=['会议记录.docx','报告草稿(1).docx','报告草稿.docx','报告草稿_旧.docx','预算.xlsx'],cur;
function draw(){l.innerHTML='';F.forEach((n,i)=>{const e=document.createElement('div');e.className='f';e.textContent=n;e.oncontextmenu=v=>{v.preventDefault();cur=i;m.style.cssText='display:block;left:'+v.clientX+'px;top:'+v.clientY+'px'};l.append(e)})}draw();
document.onclick=()=>m.style.display='none';dl.onclick=()=>{F.splice(cur,1);draw();save({files:F})};
rn.onclick=()=>{const e=l.children[cur],b=document.createElement('input');b.value=F[cur];e.replaceChildren(b);b.focus();b.select();b.onkeydown=k=>{if(k.key=='Enter'){F[cur]=b.value;draw();save({files:F})}if(k.key=='Escape')draw()}}</script>""")

BODY["grid"] = ("库存表", """
<p>双击单元格可以编辑，回车确认。</p><table id=t></table><p><button onclick="save({rows:D,saved:true});say('已保存')">保存全部</button></p><div id=msg></div>
<script>let D=[['鼠标',88,31],['键盘',129,12],['键盘膜',15,12],['耳机',210,8],['摄像头',175,5]];
function draw(){t.innerHTML='<tr><th>商品<th>单价<th>库存</tr>';D.forEach((r,i)=>{const w=t.insertRow();r.forEach((v,j)=>{const c=w.insertCell();c.textContent=v;
c.ondblclick=()=>{const b=document.createElement('input');b.size=8;b.value=D[i][j];c.replaceChildren(b);b.focus();b.select();b.onkeydown=k=>{if(k.key=='Enter'){D[i][j]=j?Number(b.value):b.value;draw()}}}})})}draw()</script>""")

BODY["prices"] = ("采购清单", "<table><tr><th>商品<th>单价（元）<th>数量</tr>%s</table>"
                  % "".join("<tr><td>%s<td>%d<td>%d</tr>" % r for r in PRICES))


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, kind="text/html; charset=utf-8"):
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        key = self.path.strip("/").split("?")[0]
        if key in BODY:
            title, body = BODY[key]
            self._send(200, _HEAD % {"title": title, "key": key} + body)
        else:
            self._send(404, "not found")

    def do_POST(self):
        key = self.path.rsplit("/", 1)[-1]
        STATE[key] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self._send(200, "{}", "application/json")


def serve(port: int) -> ThreadingHTTPServer:
    srv = ThreadingHTTPServer(("127.0.0.1", port), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv
