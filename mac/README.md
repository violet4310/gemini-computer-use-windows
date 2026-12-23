# gsa · Gemini SubAgent for macOS

[中文](#中文) · [English](#english)

## 中文

把 Gemini 桌面端当成命令行子 agent：派任务、等结果、追问、清理，不需要人守着窗口。
思路来自本仓库 [Windows 版](../README.md) 的 `gsa`，用 Swift 重写，和它没有共用代码，选项也不完全相同。
这里只有命令行，不含 Windows 版的 computer use（MCP 服务器）。

### 准备

1. 安装并登录 Gemini 桌面端。
2. 编译并放进 PATH（需要 Xcode 命令行工具）：

   ```bash
   git clone https://github.com/violet4310/gemini-computer-use-windows.git
   cd gemini-computer-use-windows/mac
   make && mkdir -p ~/.local/bin && ln -sf "$PWD/gsa" ~/.local/bin/gsa
   ```

   `~/.local/bin` 要在 PATH 里。命令链接到这个文件夹，移动文件夹后要重新链接。

3. 在“系统设置 → 隐私与安全性 → 辅助功能”里允许**调用 gsa 的应用**。终端、Claude、Claude Code、Codex 各算各的，用哪个就要允许哪个。
4. 运行 `gsa --doctor` 检查。
5. 可选：让 Claude Code 或 Codex 知道怎么用它。

   ```bash
   mkdir -p ~/.claude/skills && ln -s "$PWD/skills/gsa" ~/.claude/skills/gsa
   mkdir -p ~/.codex/skills && ln -s "$PWD/skills/gsa" ~/.codex/skills/gsa
   ```

### 使用

```bash
gsa --new "任务"                       # 新任务
gsa --resume c_xxx "追问"              # 在指定对话继续
gsa --resume c_xxx                     # 继续等之前的任务，取回结果
gsa --file 图.png --file 文.pdf "问题"  # 附件，放在哪个文件夹都行
gsa --task ~/某项目 "改一下……"          # 让 Gemini 读写这个文件夹
```

对话 ID 在提问送达后就会写到标准错误：`[chat: c_xxx]`。完整选项见 `gsa --help`。

| 退出码 | 含义 | 接下来 |
|---|---|---|
| 0 | 成功，回答在标准输出 | |
| 2 | 失败，原因在标准错误 | 看原因 |
| 3 | 等待授权 | `gsa --allow --resume ID` 或 `gsa --deny --resume ID` |
| 4 | 等待超时，任务仍在运行 | `gsa --resume ID` |

`gsa` 自己被杀掉时，任务照样在 Gemini 里继续，也用 `gsa --resume ID` 取回。

### 授权

| 请求 | 处理 |
|---|---|
| 访问 `--task` 或 `--file` 指定的文件夹 | 自动允许 |
| 其他（别的文件夹、联网、操作应用、发消息、没有备份是否继续等） | 退出码 3，请求内容写到标准错误 |
| 加了 `--allow` 的任务 | 全部自动允许 |

`--allow --resume ID` 和 `--deny --resume ID` 只处理当前这一个请求，然后继续等结果。
gsa 只点“允许”，不点“始终允许”。但有些请求本身就只问一次，比如下载 Python 包，允许后长期有效，请求内容里会写明。`--file` 授权的是文件所在的整个文件夹，不是单个文件。
允许过的文件夹可能留在 Gemini 的“关联的文件夹”里，以后的任务可以直接选用，不需要时在 Gemini 设置里移除。

### 工作方式和取舍

- **用辅助功能直接读写控件**，不用剪贴板和模拟键鼠，所以能在后台运行，不影响你打字。
- **附件只传路径**，由任务模式原地读取。没有用界面上的上传，因为系统文件面板必须切到前台。
- **以界面结果判断操作是否成功**，不看按钮的返回码，实测成功时也可能返回失败。
- **发送只点一次，从不自动重发**，避免同一个任务执行两遍。
- **提问一送达就记下对话 ID 和提问**（`~/Library/Application Support/gsa/tasks`），取回结果后删除。这样中断后能接上，不用后台常驻进程。

### 限制

- 同一时间只等一个任务，因为 Gemini 只有一个窗口。其他调用自动排队，排队时间上限也是 `--timeout`。
- 运行期间在 Gemini 里切换了对话，会以退出码 4 返回，再用 `--resume ID` 接上。
- Mac 锁屏时用不了，会直接报错；等待途中锁屏则以退出码 4 返回，解锁后用 `--resume ID` 接上。长时间派活时要让 Mac 保持解锁。
- 临时对话没有 ID，中断后取不回结果。
- 派任务、等回答、追问都在后台。只有删除对话、启动或重开窗口时，Gemini 会自己跳到前台，macOS 没有开关能禁止，gsa 会立刻切回你的应用：实测删除和重开窗口最多约 0.3 秒，删除时常常看不到；完全退出后启动可能稍长。这几秒里你自己点开 Gemini 也会被切回。
- 想完全不闪：让 Gemini 窗口一直开着（可以最小化），并且不删除对话，或用 `--temporary`。
- 行内代码的反引号会丢失，代码块正常。
- 按钮靠界面文字和控件 ID 识别。中英文界面的文字都写了，但只在英文界面实测过（Gemini 1.159.5，2026-12-22）。Gemini 大改版后可能需要更新 `Gemini.swift`。

### 开发

`main.swift` 是参数、文件和输出，`Gemini.swift` 是界面操作。`make test` 跑离线测试，不连接 Gemini。
`skills/gsa/SKILL.md` 是给 Claude 和 Codex 的调用说明。

---

## English

Use the Gemini desktop app as a command-line subagent: hand it a task, wait for the result, follow up and clean up, without anyone watching the window.
The idea comes from the `gsa` in this repository's [Windows version](../README.md). This one is a separate Swift program: it shares no code with it, and the options differ slightly.
It is only the command line. The Windows computer-use MCP server is not included. Messages and `--help` are in Chinese.

### Set up

1. Install the Gemini desktop app and sign in.
2. Build it and put it on your PATH (needs the Xcode command line tools):

   ```bash
   git clone https://github.com/violet4310/gemini-computer-use-windows.git
   cd gemini-computer-use-windows/mac
   make && mkdir -p ~/.local/bin && ln -sf "$PWD/gsa" ~/.local/bin/gsa
   ```

   `~/.local/bin` must be on your PATH. The command links to this folder, so link it again if you move the folder.
3. In System Settings → Privacy & Security → Accessibility, allow **the app that calls gsa**. Terminal, Claude, Claude Code and Codex each need their own permission.
4. Run `gsa --doctor` to check.
5. Optional: teach Claude Code or Codex how to use it.

   ```bash
   mkdir -p ~/.claude/skills && ln -s "$PWD/skills/gsa" ~/.claude/skills/gsa
   mkdir -p ~/.codex/skills && ln -s "$PWD/skills/gsa" ~/.codex/skills/gsa
   ```

### Use

```bash
gsa --new "task"                           # new task
gsa --resume c_xxx "follow-up"             # continue a given chat
gsa --resume c_xxx                         # keep waiting for an earlier task and get its result
gsa --file image.png --file doc.pdf "..."  # attachments, from any folder
gsa --task ~/project "change ..."          # let Gemini read and write this folder
```

Once the question is sent, the chat ID is written to stderr as `[chat: c_xxx]`. The answer goes to stdout.

| Exit code | Meaning | Next |
|---|---|---|
| 0 | Done | |
| 2 | Failed; the reason is on stderr | Read the reason |
| 3 | Waiting for permission | `gsa --allow --resume ID` or `gsa --deny --resume ID` |
| 4 | Timed out, but the task is still running | `gsa --resume ID` |

If `gsa` itself is killed, the task keeps running in Gemini. Get it back with `gsa --resume ID`.

### Permissions

- Folders you name with `--task`, and the folders that hold your `--file` attachments, are allowed automatically. That covers the whole folder, not just the file.
- Any other request (another folder, network, controlling apps, sending messages, continuing without a backup) returns exit code 3 with the request on stderr.
- `gsa --allow "task"` allows every request in that task.
- `gsa` clicks "Allow", never "Always allow". Some requests are only asked once, such as downloading Python packages, so allowing those is permanent. The request text says so.
- Allowed folders may stay in Gemini's connected folders. Remove them in Gemini's settings if you no longer want them there.

### Limits

- One task at a time, because Gemini has one window. Other calls queue, for up to `--timeout` seconds.
- It does not work while the Mac is locked.
- Sending tasks, waiting and following up all happen in the background. Gemini brings itself to the front only when a chat is deleted, when it starts, or when its window is reopened. macOS has no switch to forbid that, so `gsa` switches back at once: at most about 0.3 s when deleting or reopening in our tests, often not visible when deleting, possibly longer on a cold start. If you open Gemini yourself during those few seconds, you are switched back too.
- For no flash at all, keep the Gemini window open (minimized is fine) and don't delete chats, or use `--temporary`.
- If you switch chats in Gemini while it waits, it returns exit code 4. Use `--resume ID` to pick the task up again.
- Temporary chats have no ID, so an interrupted one can't be recovered.
- Backticks around inline code are lost. Code blocks are fine.
- It finds controls by their text and IDs. Labels for the English and Chinese UI are included, but only the English UI was tested (Gemini 1.159.5, 2026-12-22). A redesign may need changes in `Gemini.swift`.

### Development

`main.swift` handles options, files and output; `Gemini.swift` drives the app. `make test` runs offline tests that never contact Gemini.
