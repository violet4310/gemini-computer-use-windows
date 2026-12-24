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
gsa --new "任务"                                    # 新任务
gsa --resume c_xxx "追问"                            # 在指定对话继续
gsa --resume c_xxx                                  # 继续等之前的任务，取回结果
gsa --file /路径/图.png "问题"             # 图片、PDF、文本都用 --file，可多次指定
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
   - 5：需要有人到 Mac 前处理（系统权限框、密码等）。把标准错误里的内容告诉用户，处理后用 `gsa --resume ID` 继续，不要反复重试。
4. **不要重发同一个任务**：超时或 `gsa` 被杀掉时，任务仍在 Gemini 里运行，重发会做两遍。用 `gsa --resume ID` 取回。任务可能要几分钟，用后台方式运行，或把 `--timeout 秒数` 设得比自己的命令时限短。互不相关的任务可以同时发起，会并行执行；会改同一批文件或操作同一个应用的不要并行。并行时一律用 `--new` 或 `--resume ID`，不要依赖“当前对话”。不想继续了就用 `gsa --stop --resume ID`。
5. **核实结果**：改了文件就自己检查改动，不要只信 Gemini 的说法。
6. **清理**：删除对话会让 Gemini 窗口弹到用户面前，所以默认不删，也不加 `--cleanup`。结束时告诉用户留下了哪些对话，用户同意后再用 `gsa --delete-chat ID --delete-chat ID` 一次删完。只删自己建的，删除不可恢复。

## 让 Gemini 操作 Mac 应用

Gemini 自带 computer use，应用在它的虚拟屏里运行，不打扰用户。直接派任务即可：

```bash
gsa --new "用操作电脑功能打开计算器，点按钮算 4827 × 37。必须操作界面，不要心算。只输出结果"
```

每个新应用和保存等敏感操作都会以退出码 3 请示，一个任务可能请示多次，每次都看清应用和动作再决定。做完要自己核实结果，比如检查文件是否真的生成。

## 让 Gemini 操作远程服务器

```bash
gsa --ssh 用户@主机 "任务"                         # 整台机器
gsa --ssh 用户@主机:~/项目 "任务"                   # 指定远程工作文件夹
gsa --task ~/本地项目 --ssh 用户@主机:~/项目 "任务"   # 本地和远程一起用
gsa --resume c_xxx --ssh 用户@主机 "追问"           # 追问时要再写一次 --ssh
```

- 要先能用 `ssh 用户@主机` 免密登录。gsa 负责登录，Gemini 借用连接，接触不到私钥。
- **指定的机器上所有命令都会自动放行，包括修改和删除**，不再逐条请示。所以只在用户要求操作那台机器时使用，并在提问里写明能改哪里、不能碰什么（别人的文件、密钥、sudo、正在运行的服务）。
- 工作文件夹只是告诉 Gemini 在哪里干活，不限制它访问别处。
- 仍以退出码 3 请示的，是格式不符或不在那台机器上执行的命令，看清再决定。
- 只想让它看、又不放心时，自己运行 `ssh` 取出内容，再交给 Gemini 分析。

## 授权

`--task` 和 `--file` 指定的文件夹会自动允许。所以只指定任务真正需要的文件夹，不要直接给主目录。

退出码 3 表示 Gemini 还要别的权限，请求内容在标准错误里：

- 属于用户交代的任务范围：`gsa --allow --resume ID`，继续等结果。
- 用户明确说过以后都允许这个应用：用 `gsa --always --resume ID`，会长期生效；派任务时也能直接加 `--always`。用户没说过就用 `--allow`。
- 选项里没有“允许”之类的：看标准错误列出的选项，用 `gsa --choose "选项文字" --resume ID` 选一个。
- 超出范围，或不需要：`gsa --deny --resume ID`，Gemini 会换个办法或说明做不到。
- 会发消息、付款、删除数据、把内容发到外面，或写明只问一次（允许后长期有效，如下载 Python 包），而用户没有要求过：先问用户。

`gsa --allow "任务"` 会预先允许整个任务里的所有请求，只在用户同意完全放行时使用。
