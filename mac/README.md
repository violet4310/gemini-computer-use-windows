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
   git clone https://github.com/violet4310/gemini-desktop-superpowers.git
   cd gemini-desktop-superpowers/mac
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
| 5 | 需要有人到 Mac 前处理：macOS 的权限框、密码等 | 处理后 `gsa --resume ID` |

`gsa` 自己被杀掉时，任务照样在 Gemini 里继续，也用 `gsa --resume ID` 取回。

### 授权

| 请求 | 处理 |
|---|---|
| 访问 `--task` 或 `--file` 指定的文件夹 | 自动允许 |
| 在 `--ssh` 指定的机器上执行命令 | 自动允许 |
| 其他（别的文件夹、联网、操作应用、发消息、没有备份是否继续等） | 退出码 3，请求内容写到标准错误 |
| 加了 `--allow` 的任务 | 全部自动允许 |

`--allow --resume ID` 和 `--deny --resume ID` 只处理当前这一个请求，然后继续等结果。
`--allow` 只允许这一次。应用类的请求可以改用 `--always --resume ID`，以后不再询问，没有这个选项的请求只允许一次。派任务时也能直接加 `--always`。它会改 Gemini 的长期设置。遇到没见过的选项，错误信息会把选项列出来，用 `--choose "选项文字" --resume ID` 点其中一个。但有些请求本身就只问一次，比如下载 Python 包，允许后长期有效，请求内容里会写明。`--file` 授权的是文件所在的整个文件夹，不是单个文件。
允许过的文件夹可能留在 Gemini 的“关联的文件夹”里，以后的任务可以直接选用，不需要时在 Gemini 设置里移除。

### 让 Gemini 操作 Mac 应用

Gemini 桌面端自带 computer use（“操作电脑”），用 gsa 派任务就能调用。应用在 Gemini 自己的虚拟屏里运行，不占你的屏幕和鼠标。

```bash
gsa --new "用操作电脑功能打开计算器，点按钮算 4827 × 37，只输出结果"
```

- 要先在 Gemini 设置里开启“操作电脑”。
- 每个没有“始终允许”过的应用，以及保存等敏感操作，都会以退出码 3 请示，用 `--allow --resume ID` 逐个处理。请求内容会写明应用和动作。
- 提问里写明“必须操作界面，不要心算或用脚本”，否则 Gemini 可能走捷径。

### 让 Gemini 操作远程服务器

```bash
gsa --ssh 用户@主机:~/项目 "修好测试并运行"
gsa --task ~/本地项目 --ssh 用户@主机:~/项目 "把本地改动传上去，跑一遍测试"
```

- 先确认 `ssh 用户@主机` 不用输密码就能登录。端口、跳板机等写在 `~/.ssh/config`，`--ssh` 后面写那里的名称即可。
- **在这台机器上执行的命令全部自动允许，包括修改和删除。** 工作文件夹只是告诉 Gemini 在哪里干活，不是限制。Gemini 拥有该账号的全部权限，命令和输出会发给 Google。
- 自动允许只认“整条命令就是发往这台机器的一个 ssh”，前后夹带别的就会照常以退出码 3 请示。
- Gemini 的命令沙箱读不到 `~/.ssh`，所以由 gsa 登录，Gemini 借用这条连接。没有选择把 `~/.ssh` 授权给它，那样它能读写私钥。连接闲置 8 小时后自动断开，立即断开用 `ssh -S /tmp/gsa-$(id -u)/用户@主机 -O exit 用户@主机`。
- 它是逐条执行远程命令，不是把整个项目打开成远程工作区。

### 工作方式和取舍

- **用辅助功能直接读写控件**，不用剪贴板和模拟键鼠，所以能在后台运行，不影响你打字。
- **附件只传路径**，由任务模式原地读取。没有用界面上的上传，因为系统文件面板必须切到前台。
- **以界面结果判断操作是否成功**，不看按钮的返回码，实测成功时也可能返回失败。
- **发送只点一次，从不自动重发**，避免同一个任务执行两遍。
- **提问一送达就记下对话 ID 和提问**（`~/Library/Application Support/gsa/tasks`），取回结果后删除。这样中断后能接上，不用后台常驻进程。

### 限制

- 可以同时运行多个调用，任务会并行。只有发送提问和读取结果时要轮流用窗口，其他调用自动排队。`--chat` 和 `--temporary` 在回答完之前会一直占着窗口。同一个应用不能被两个任务同时操作，Gemini 会让后一个等着。
- 系统弹窗要持续约 15 秒、且任务没有进展才会报出来。弹窗也可能来自别的应用，所以退出码 5 会附上弹窗文字。
- 等待期间你可以在 Gemini 里看别的对话，任务有结果时 `gsa` 会切回去读取。如果输入框里有你没发出的草稿，它不会切走，而是以退出码 4 返回，之后用 `--resume ID` 接上。
- Mac 锁屏时用不了，会直接报错；等待途中锁屏则以退出码 4 返回，解锁后用 `--resume ID` 接上。长时间派活时要让 Mac 保持解锁。
- 临时对话没有 ID，中断后取不回结果。
- 派任务、等回答、追问都在后台。只有删除对话、启动或重开窗口时，Gemini 会自己跳到前台，macOS 没有开关能禁止，gsa 会立刻切回你的应用：实测删除和重开窗口最多约 0.3 秒，删除时常常看不到；完全退出后启动可能稍长。这几秒里你自己点开 Gemini 也会被切回。
- 想完全不弹：把 Gemini 窗口最小化，不要关掉，并且不用 `--cleanup`，对话攒着以后一起删。窗口关着时 gsa 必须重新打开它，会弹一下，然后自动收进 Dock。最小化时删除对话，或用 `--mode` 换成另一个模型，窗口会弹出 1～3 秒再收回。
- 行内代码的反引号会丢失，代码块正常。
- 按钮靠界面文字和控件 ID 识别。各种语言的文字直接读自 Gemini 安装包，100 种语言都核对过没有歧义，但只在英文界面（部分授权框为中文）实际操作过（Gemini 1.159.5，2026-12-24）。Gemini 大改版后可能需要更新 `Gemini.swift`。

### 开发

`main.swift` 是参数、文件和输出，`Gemini.swift` 是界面操作，`Labels.swift` 从 Gemini 安装包读取各语言的界面文字，`Remote.swift` 管远程连接和自动允许的判断。`make test` 跑离线测试，不连接 Gemini。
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
   git clone https://github.com/violet4310/gemini-desktop-superpowers.git
   cd gemini-desktop-superpowers/mac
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
| 5 | Someone has to act at the Mac: a macOS dialog, a password | Then `gsa --resume ID` |

If `gsa` itself is killed, the task keeps running in Gemini. Get it back with `gsa --resume ID`.

### Permissions

- Folders you name with `--task`, and the folders that hold your `--file` attachments, are allowed automatically. That covers the whole folder, not just the file.
- Commands on the machine you name with `--ssh` are allowed automatically.
- Any other request (another folder, network, controlling apps, sending messages, continuing without a backup) returns exit code 3 with the request on stderr.
- `gsa --allow "task"` allows every request in that task.
- `--allow` allows it once. For app requests you can use `--always --resume ID` instead: Gemini stops asking about that app. Requests without that option are allowed once. You can also add `--always` when sending a task. It changes a long-term Gemini setting. For choices `gsa` has not seen before, the message lists the options; pick one with `--choose "option text" --resume ID`. Some requests are only asked once, such as downloading Python packages, so allowing those is permanent. The request text says so.
- Allowed folders may stay in Gemini's connected folders. Remove them in Gemini's settings if you no longer want them there.

### Let Gemini operate Mac apps

The Gemini app has its own computer use. Tasks sent with gsa can use it, and the apps run on Gemini's virtual display, away from your screen and mouse.

```bash
gsa --new "Use computer use to open Calculator, click the buttons for 4827 × 37, and output only the result"
```

- Turn on computer use in Gemini's settings first.
- Each app you have not set to "Always allow", and sensitive steps such as saving, return exit code 3. Handle them one by one with `--allow --resume ID`. The request names the app and the action.
- Say in the task that Gemini must use the interface; otherwise it may take a shortcut.

### Let Gemini work on a remote server

```bash
gsa --ssh user@host:~/project "fix the tests and run them"
gsa --task ~/project --ssh user@host:~/project "upload my local changes and run the tests"
```

- `ssh user@host` must already work without a password. Put ports and jump hosts in `~/.ssh/config` and pass the name you use there.
- **Every command on that machine is allowed automatically, including changes and deletions.** The folder only tells Gemini where to work; it is not a limit. Gemini has all the rights of that account, and commands and their output are sent to Google.
- Only a command that is exactly one ssh call to that machine is allowed. Anything added before or after it returns exit code 3 as usual.
- Gemini's command sandbox cannot read `~/.ssh`, so `gsa` logs in and Gemini borrows the connection. Giving it `~/.ssh` would let it read and change your private key. The connection closes after 8 idle hours; to close it now, run `ssh -S /tmp/gsa-$(id -u)/user@host -O exit user@host`.
- Gemini runs remote commands one at a time. It does not open the project as a remote workspace.

### Limits

- You can run several calls at once and the tasks run in parallel. Calls only take turns using the window to send prompts and read results. `--chat` and `--temporary` hold the window until they are answered. Two tasks cannot operate the same app at once; Gemini makes the second one wait.
- Exit code 5 means someone has to act at the Mac: a macOS permission dialog or a password. A system dialog is reported after about 15 seconds without progress, with its text, because it may belong to another app. Then use `--resume ID`.
- It does not work while the Mac is locked.
- Sending tasks, waiting and following up all happen in the background. Gemini brings itself to the front only when a chat is deleted, when it starts, or when its window is reopened. macOS has no switch to forbid that, so `gsa` switches back at once: at most about 0.3 s when deleting or reopening in our tests, often not visible when deleting, possibly longer on a cold start. If you open Gemini yourself during those few seconds, you are switched back too.
- For no pop-up at all, minimize the Gemini window instead of closing it, skip `--cleanup`, and delete chats later in one go. If the window is closed, gsa has to reopen it: it shows briefly, then goes to the Dock. While minimized, deleting a chat or switching to another model with `--mode` shows the window for 1–3 s before it is minimized again.
- You can look at other chats in Gemini while a task runs. `gsa` switches back to read the result. If you have an unsent draft, it leaves the window alone and returns exit code 4; use `--resume ID` later.
- Temporary chats have no ID, so an interrupted one can't be recovered.
- Backticks around inline code are lost. Code blocks are fine.
- It finds controls by their text and IDs. Labels for every language are read from the installed Gemini app. All 100 languages were checked for ambiguity, but only the English UI, with some permission boxes in Chinese, was actually operated (Gemini 1.159.5, 2026-12-24). A redesign may need changes in `Gemini.swift`.

### Development

`main.swift` handles options, files and output; `Gemini.swift` drives the app; `Labels.swift` reads the UI text for each language from the Gemini app; `Remote.swift` handles the SSH connection and decides which remote commands are allowed. `make test` runs offline tests that never contact Gemini.
