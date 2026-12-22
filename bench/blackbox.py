"""A small desktop app that exposes nothing to UI Automation (tkinter), for the bench."""

import json
import sys
import tkinter as tk

out = sys.argv[1]
root = tk.Tk()
root.title("库存管家")
root.geometry("620x460+500+200")
font = ("Microsoft YaHei", 13)
log = []
box = tk.Listbox(root, font=font, height=8, exportselection=False)
for n in ("锤子", "螺丝刀", "扳手", "螺丝刀套装", "卷尺", "电钻"):
    box.insert("end", n)
box.pack(fill="x", padx=20, pady=12)
row = tk.Frame(root)
row.pack()
tk.Label(row, text="数量", font=font).pack(side="left")
qty = tk.Entry(row, font=font, width=10)
qty.pack(side="left", padx=8)
status = tk.Label(root, text="请选择商品", font=font)


def act(kind):
    sel = box.curselection()
    log.append([kind, box.get(sel[0]) if sel else None, qty.get()])
    status.config(text="%s：%s × %s" % tuple(log[-1]))
    with open(out, "w", encoding="utf-8") as f:
        json.dump(log, f, ensure_ascii=False)


for kind in ("入库", "出库"):
    tk.Button(row, text=kind, font=font, command=lambda k=kind: act(k)).pack(side="left", padx=8)
status.pack(pady=16)
root.mainloop()
