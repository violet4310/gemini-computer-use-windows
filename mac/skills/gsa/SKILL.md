---
name: gsa
description: >-
  Delegate a subtask to the Gemini desktop app on macOS through the `gsa` command line, and get the
  answer back on stdout. Use when the user asks to use Gemini, gsa, or the Gemini desktop app as a
  subagent, to read images or PDFs with Gemini, or to get a Gemini second opinion.
---

# 用 gsa 调用 Gemini 桌面端

`gsa` 会等 Gemini 做完，把回答写到标准输出，对话 ID 等信息写到标准错误。

```bash
gsa --new --cleanup "任务"                          # 一次性任务，完成后删除对话
gsa --new "任务"                                    # 需要追问时保留对话
gsa --resume c_xxx "追问"                            # 在指定对话继续
gsa --resume c_xxx                                  # 继续等之前的任务，取回结果
gsa --cleanup --file /路径/图.png "问题"             # 图片、PDF、文本都用 --file，可多次指定
gsa --task /路径/项目 "任务"                         # 让 Gemini 读写这个文件夹
gsa --new - < prompt.txt                            # 长提问走标准输入
```

## 规则

1. **写清上下文**：Gemini 看不到当前对话，要写明目标、背景、文件的完整路径、允许改动的范围和完成标准。
2. **记下对话 ID**：提问送达后标准错误里会出现 `[chat: c_xxx]`。追问、取结果、删除都用它。不带 `--resume` 的追问会发到窗口当前的对话，用户可能已经切走，不要用。
3. **看退出码**：
   - 0：成功。
   - 2：失败，原因在标准错误。提示锁屏时，请用户解锁 Mac，不要反复重试。
   - 3：等待授权，见下文。
   - 4：任务仍在运行，用 `gsa --resume ID` 继续等。
4. **不要重发同一个任务**：超时或 `gsa` 被杀掉时，任务仍在 Gemini 里运行，重发会做两遍。用 `gsa --resume ID` 取回。任务可能要几分钟，用后台方式运行，或把 `--timeout 秒数` 设得比自己的命令时限短。同时发起多个调用会自动排队。不想继续了就用 `gsa --stop`。
5. **核实结果**：改了文件就自己检查改动，不要只信 Gemini 的说法。
6. **清理**：只删自己建的对话，用 `gsa --delete-chat ID`。删除不可恢复。

## 授权

`--task` 和 `--file` 指定的文件夹会自动允许。所以只指定任务真正需要的文件夹，不要直接给主目录。

退出码 3 表示 Gemini 还要别的权限，请求内容在标准错误里：

- 属于用户交代的任务范围：`gsa --allow --resume ID`，继续等结果。
- 超出范围，或不需要：`gsa --deny --resume ID`，Gemini 会换个办法或说明做不到。
- 会发消息、付款、删除数据、把内容发到外面，或写明只问一次（允许后长期有效，如下载 Python 包），而用户没有要求过：先问用户。

`gsa --allow "任务"` 会预先允许整个任务里的所有请求，只在用户同意完全放行时使用。
