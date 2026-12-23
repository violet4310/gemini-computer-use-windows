# Gemini Desktop Superpowers

## 你的 Gemini 会员，不该只用来聊天。

**给 Gemini 桌面端装上两个超能力：在 Windows 上亲手操作电脑，给任何 AI agent 当打工仔。**

### 🖥️ 官方的“操作电脑”只给了 Mac？Windows 的，这里有。

说一句话，Gemini 就自己看屏幕、点鼠标、敲键盘，把活干完。

- 👀 **真的看得懂屏幕。** 按钮、输入框、菜单、图片里的字全都认得，看不懂的直接截图看。
- 🖱️ **真的会动手。** 打开软件、填表、打字、保存，网页和 Windows 软件通吃，跨应用也行。
- 📱 **手机一句话，电脑就开工。** 人躺在沙发上，在手机的 Gemini 里派活，家里的电脑自己动起来。
- 🎯 **不是演示，是考过试的。** [16 道真实操作题](#测试题bench)，第一遍就过了 15 道，剩下一道修好 bug 后也过了。只看结果判分，不听 Gemini 自己吹。

### 🤖 一行命令，把 Gemini 桌面端变成任何 AI agent 的打工仔。

Claude Code、Codex、Antigravity，能跑命令就能指挥它：读图、看 PDF、改代码、操作电脑，Mac 上还能几个任务同时开工。

```bash
gsa --new "把这件事干了"
```

- 🔥 **Antigravity 额度见底？** 换 Gemini 接着干，[两边额度分开算](https://support.google.com/googleone/answer/16286513?hl=en)。
- 🤝 **AI 指挥 AI。** 派活、追问，Mac 上连权限都能审批，全程不用你盯着。
- 👻 **后台隐身干活。** Mac 上窗口收在 Dock 里，它干它的，你忙你的。
- 🔑 **不用 Gemini API key。** 登录了 Gemini 桌面端就能用。

---

## Your Gemini subscription can do more than chat.

**Two superpowers for the Gemini desktop app: hands-on computer use on Windows, and a job as a subagent for any AI agent.**

### 🖥️ Google shipped computer use for the Mac app. Here it is for Windows.

Say what you want. Gemini reads the screen, moves the mouse, types, and gets it done.

- 👀 **It understands the screen.** Buttons, fields, menus, even text inside images. When text is not enough, it takes a screenshot.
- 🖱️ **It does the work.** Opens apps, fills in forms, types and saves, across websites and Windows apps.
- 📱 **Start it from your phone.** Send the task in Gemini on your phone, and your PC at home gets to work.
- 🎯 **Tested, not staged.** [16 real tasks](#bench): 15 passed first time, and the last one passed after a bug fix. Scored on results, not on what Gemini claims.

### 🤖 One command turns it into a subagent for any AI agent.

Claude Code, Codex, Antigravity: anything that can run a shell command can direct it to read images and PDFs, edit code and operate your computer. On a Mac, tasks run in parallel.

- 🔥 **Out of Antigravity quota?** Carry on with Gemini. [Each product has its own limits](https://support.google.com/googleone/answer/16286513?hl=en).
- 🤝 **AI directing AI.** Send tasks and follow up. On a Mac, it can answer permission requests too.
- 👻 **Works in the background.** On a Mac, the window stays in the Dock while you do something else.
- 🔑 **No Gemini API key.** If you are signed in to the desktop app, you are ready.

---

[中文](#中文) · [English](#english)

| | Windows | macOS |
|---|---|---|
| Computer use | [安装](#安装) · [Install](#install) | Gemini 自带，`gsa` 可直接调用 · [Built in, works with `gsa`](mac/README.md#let-gemini-operate-mac-apps) |
| `gsa` 命令行 / CLI | [`bin/gsa.cmd`](bin/gsa.cmd) · [用法](#gsagemini-桌面端命令行把-gemini-当子-agent可选) · [Usage](#gsa-a-command-line-for-the-gemini-desktop-app-optional) | [`mac/`](mac/) · [用法](mac/README.md#中文) · [Usage](mac/README.md#english) |

仓库根目录是 Windows 版，`mac/` 是 macOS 版。The repository root is the Windows version; `mac/` is the macOS version.

> 非 Google 官方项目，与 Google 无关联。Unofficial; not affiliated with or endorsed by Google.
>
> “官方只给了 Mac”依据 2026-12-23 的 [Gemini 桌面端官方页面](https://gemini.google/desktop/)。As of 2026-12-23, that page lists computer use only for the Mac app.

Windows computer use 的工作方式 · How computer use on Windows works:

```
Gemini (Google cloud) ──https──> ngrok / Cloudflare tunnel ──> 127.0.0.1:8765/mcp  (gcu.server, this PC)
                                                              ├─ read the screen: UI Automation + OCR → text
                                                              ├─ see a picture:   screenshot → pasted into the Gemini chat (look)
                                                              └─ act:             SendInput mouse / keyboard
```

---

## 中文

### 这是什么

Gemini 桌面端可以通过"已关联的应用 → + 自定义"接入远程 MCP 服务器。本项目就是这样一个服务器，跑在你自己的电脑上，给 Gemini 提供一组"电脑操作"工具。你在 Gemini 里（电脑或手机）用中文布置任务，比如：

> 用电脑操作工具打开记事本，写一首关于冬天的四行小诗，保存到桌面，文件名叫 冬天.txt

Gemini 会自己读屏、点击、输入，直到做完。

### 它怎么"看"屏幕

实测发现：**MCP 工具返回的图片，Gemini 看不到**（试了 5 种方式，见 [docs/FINDINGS.md](docs/FINDINGS.md)）。所以用两种办法：

1. **文字读屏（默认，每一步都有）**
   - **UI Automation** 读出窗口里的按钮、输入框、菜单、列表项，包括名称、值、状态和位置。
   - **Windows 自带 OCR** 补上控件树里没有的文字，比如网页、图片里的字。
   - 每一项都带编号 `[n]` 和坐标，Gemini 可以按编号、文字或坐标点击。
2. **真截图（按需，`look` 工具）**：Gemini 能看到**贴进它自己对话框里的图片**。模型调用 `look` 后结束这一轮；电脑上的 Gemini 窗口找到这个对话，把标好编号和刻度的截图贴进去发出；模型下一轮看图继续。图标、颜色、布局、画布这类文字描述不了的内容靠它。

### 工具

| 工具 | 作用 |
|---|---|
| `observe` | 列出打开的窗口，以及当前窗口的控件和文字（带编号和坐标） |
| `click` | 点击 `[n]`、可见文字或坐标；支持右键、双击 |
| `type_text` | 输入文字（支持中文），可先点输入框，可选回车或替换原内容 |
| `press_keys` | 快捷键，如 `ctrl+s`、`alt+tab`、`win+r` |
| `scroll` / `drag` | 滚动、拖动 |
| `open_app` | 按开始菜单名称、命令、文件路径或网址打开 |
| `switch_window` | 切换窗口 |
| `look` | 截当前窗口或整个屏幕，标上编号，贴进 Gemini 对话；窗口被挡住时直接截窗口本身 |
| `do_steps` | 一次调用连做多步（最多 25 步），如 `["click [12]", "type_enter 北京", "keys ctrl+s"]`；弹出新窗口就提前停下 |

每个操作都会返回操作后的新画面描述。每次工具调用都要绕 Google 云端走一趟（几秒），所以能预判的几步用 `do_steps` 一次做完会快很多。

### 安装

需要：Windows 10/11、Python 3.12、Gemini 桌面端（设置里有"已关联的应用 → + 自定义"）。

```powershell
git clone https://github.com/violet4310/gemini-desktop-superpowers.git
```

```powershell
cd gemini-desktop-superpowers
```

```powershell
python -m venv .venv
```

```powershell
.\.venv\Scripts\pip install -r requirements.txt
```

**公网隧道**（Gemini 的工具调用来自 Google 云端，所以需要一个 https 地址），二选一：

- **ngrok（推荐，地址固定）**：注册免费账号，把 `ngrok.exe` 放到 `tools\ngrok\`，运行 `scripts\set_ngrok_token.ps1` 粘贴你的 authtoken（输入不显示），再把 ngrok 后台给你的免费域名（形如 `xxx.ngrok-free.dev`）写进项目根目录的 `ngrok-domain.txt`。
- **Cloudflare 临时隧道**：把 `cloudflared.exe` 放到 `tools\`。不用注册，但每次重启地址都会变，要在 Gemini 里重新添加。

### 启动

```powershell
powershell -ExecutionPolicy Bypass -File .\start.ps1
```

脚本会打印 `Custom app address for Gemini: https://…/mcp`（也写进 `state\address.txt`）。隧道或服务器停了会自动重启。

可选，登录 Windows 后自动在后台启动：

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install_autostart.ps1
```

### 在 Gemini 里添加

设置 → 个性化智能服务 → 已关联的应用 → **+ 自定义** → 填入上面的地址 → 勾选风险确认 → 关联 → Google 账号页点"同意并继续" →（ngrok 免费版提示页点 Visit Site）→ **在电脑上批准**（屏幕会弹出"是/否"框）→ 保存。

然后打开这个应用的详情页，把"写入/删除"下拉框改成"允许"，所有工具一次改好，就不用每一步都点"允许一次"。工具定义变了以后，Gemini 会把它重置成"始终询问"，需要再改一次。

### 手机上用、合盖用

模型在 Google 云端运行，工具调用由云端直接发到这台电脑，所以在手机上的 Gemini 里布置任务也可以（同一账号、对话同步）。文字读屏和所有操作不依赖电脑上的 Gemini 窗口；`look` 截图需要电脑上的 Gemini 开着（最小化也行），输入框里不要留着没发的字。

在手机上用 `look` 时的流程：

1. Gemini 调用 `look` 后，会用一句带"截图码 XXXXXX"的话结束回答。
2. 等十几秒到一分钟，电脑上的 Gemini 会把截图作为一条新消息（以你的名义）发进同一个对话。
3. Gemini 看到截图后自己接着做。

电脑端找这个对话，按下面的顺序只找一遍，最多一分钟左右：

1. 先看当前打开的对话；
2. 再看置顶的第一个和普通的第一个对话（正在用的对话会排到它那一组的最前面），并用 Gemini 自带的搜索查截图码；15 秒后再这样找一次；
3. 还找不到，就刷新一次对话列表，把侧边栏里的对话完整翻一遍。

截图只会贴进显示了截图码的那个对话；找不到就什么都不贴，下一次工具调用会告诉 Gemini 改用文字读屏（observe）。笔记本合盖运行：插电时把"合上盖子"设成"不采取任何操作"；没有外接屏时可以用一个虚拟显示器驱动，保证桌面还在。

### 安全

这个服务器能操作你的电脑，请认真对待。

- **必须登录**：每个请求都要带 OAuth 令牌。新客户端关联时，必须有人**在这台电脑上**点"是"批准，外网无法自行批准。令牌只以哈希形式保存在 `state\auth.json`，删掉这个文件即可让所有客户端失效。
- **随时暂停**：按 `Ctrl+Alt+End`，或把鼠标移到主屏左上角；再按 `Ctrl+Alt+End` 恢复。
- **管理员确认（UAC）和锁屏**：这类窗口在 Windows 的安全桌面上，程序看不到也点不了，只能你自己点"是"或"否"。窗口开着时，Gemini 每次调用工具都会收到提示，让它请你去处理。
- **不许操作 Gemini 自己的窗口**（防止它替自己点"允许"），也不许点登录批准框。
- **不输入密码**：焦点在密码框时拒绝输入。输入过程中窗口焦点一变就立即停止。
- **截图范围**：`look` 默认只截当前窗口，截图会进入你的 Gemini 对话记录；10 分钟最多 30 张。
- 所有操作记录在 `state\actions.log`。`state\`、`ngrok-domain.txt`、`tools\` 都在 `.gitignore` 里，不要把它们提交或分享出去。
- 你的隧道地址就是这台电脑的入口，不要公开它。

### gsa：Gemini 桌面端命令行，把 Gemini 当子 agent（可选）

`gsa`（Gemini SubAgent）从命令行给电脑上的 Gemini 桌面端发问题，等它答完，把回答打印出来（也存进 `state\ask\`）。它操作的就是 Gemini 桌面端本身：同一账号、同样的额度，用 UI Automation 找到输入框、粘贴、回车、读出回答。别的 agent（比如 Claude Code）可以借它把活交给 Gemini。

**用 Mac 的话看 [mac/README.md](mac/README.md)**：那是单独的 Swift 版，安装方法和选项不同。以下是 Windows 版。

把 `bin` 加进用户 PATH 后，新开的终端里可以直接用：

```powershell
[Environment]::SetEnvironmentVariable("Path", [Environment]::GetEnvironmentVariable("Path", "User") + ";" + (Resolve-Path .\bin), "User")
```

```powershell
gsa --new "问题"
```

```powershell
gsa --task Desktop --cleanup "读一下 Desktop 里某个文件夹的 README，总结三点"
```

- `--new` 开新对话；`--task 文件夹` 用"任务"模式，Gemini 自己读已授权的文件夹
- `--mode 氦|Neon|Carbon` 选模型，`--modes` 列出可选模型（名称以界面为准）
- `--file 路径` 把文件内容附在问题后面；`-` 从标准输入读问题
- `--cleanup` 读完回答就删掉这个对话；`--delete-chat 标题` 按标题删对话
- `--timeout 秒数` 最多等多久，默认 3600（1 小时），`0` 表示不限时；超时后 Gemini 可能还在做，对话会留在 Gemini 窗口里
- 粘贴问题时 Gemini 窗口会到前面约一秒，然后切回原窗口
- Gemini 用久了会弹出"休息一下"提醒盖住整个窗口，`gsa` 和 `look` 会自动点"知道了"；聊天搜索面板开着时，`gsa` 会先关掉它
- Gemini 在后台时有时会停止刷新界面（被最大化的浏览器等完全盖住时最常见）：回答其实已经生成好了，却一直显示不出来。`gsa` 等待时如果回答 15 秒没有变化，会把 Gemini 切到前面、鼠标在上面划过一下，再把焦点和鼠标位置还原。只在没有工具调用在执行、并且 10 秒内没有任何键鼠输入时才这样做，以免打断 Gemini 的操作或你正在打字
- 在 PowerShell 里，问题里不要用中文双引号“”（PowerShell 会把它当成字符串的引号，把问题拆开），可以用「」，或者把问题放进文件用 `--file`
- Windows PowerShell 5.1 往程序传管道数据默认用 ASCII，中文会变成问号。用 `... | gsa -` 之前先运行 `$OutputEncoding = [System.Text.UTF8Encoding]::new($false)`；`gsa` 发现问题变成一串问号时会拒绝发送
- 实测（2026-12-20）：**建议用任务模式**（`--task`），Carbon、Neon、氦都能正常操作电脑。普通对话里不稳定：Carbon 有时连"1 加 1 等于几"都拒答，Neon 和 Carbon 遇到电脑自动化代码会把回答换成"我只是一个语言模型…"，氦偶尔会说"没有可用的工具"

### 测试题（bench）

`bench/` 里有 16 道操作题：网页、Windows 软件、跨应用，还有一个读屏接口读不到内容的程序。题目通过 gsa 交给 Gemini，按网页收到的数据、文件内容和窗口里的数字判分，不看 Gemini 自己怎么说。

```powershell
.venv\Scripts\python.exe bench\bench.py --list
.venv\Scripts\python.exe bench\bench.py --mode Neon
```

跑的时候会用真实的鼠标键盘，大约 45 分钟，期间不要动电脑。2026-12-22 用 Neon 跑的结果：第一遍 15/16；没过的画图题是本项目的 bug 造成的，修好后重跑通过。每题基本只跑了一遍，平均 2 分 40 秒。

### 已知限制

- 每次工具调用都经过 Google 云端，单步有几秒延迟；模型有时会先思考一两分钟。
- `look` 每用一次就多一轮对话（约 10～30 秒），所以平时用文字读屏。
- 以管理员身份运行的窗口会拒绝模拟输入（Windows UIPI）。
- OCR 偶尔认错字，按文字点击时允许少量误差。
- `do_steps` 每步之后按动作类型盯一段固定时间（快捷键、回车之后 1.5 秒，点击 0.6 秒），这段时间内弹出新窗口或对话框就停下；比这更慢才弹出的窗口可能拦不住。
- `gsa` 依赖 Gemini 桌面端的界面结构（当前测试版本 1.29.2，中文界面），界面改版后可能需要调整。

### 文件

| 路径 | 内容 |
|---|---|
| `gcu/server.py` | MCP 服务器和工具定义 |
| `gcu/desktop.py` | 观察、目标定位和各项操作（单一工作线程） |
| `gcu/observe.py` | UI Automation、OCR 和截图 |
| `gcu/vision.py` | `look`：截图、标注、贴进 Gemini 对话 |
| `gcu/winapi.py` | DPI、SendInput、窗口管理、暂停开关 |
| `gcu/auth.py`、`gcu/approve.py` | OAuth 和本机批准 |
| `gcu/apps.py` | 查找和启动程序 |
| `gcu/ask.py`、`bin/gsa.cmd` | `gsa` 命令（Windows） |
| `mac/` | `gsa` 命令（macOS，Swift） |
| `gcu/probe.py` | 图片传递方式的实验工具（`GCU_PROBE=1` 时才启用） |
| `start.ps1` | 启动隧道和服务器，并在它们停掉时重启 |
| `scripts/` | 设置 ngrok 令牌、开机自启、本地测试脚本 |
| `docs/FINDINGS.md` | Gemini 自定义应用的实测结论 |

---

## English

### What it is

The Gemini desktop app can connect to a remote MCP server as a custom app ("Connected apps → + Custom"). This project is such a server. It runs on your own PC and gives Gemini a set of computer-control tools. You then ask Gemini, on the PC or on your phone, to do something like:

> Use the computer tools to open Notepad, write a four-line poem about winter and save it on the desktop as winter.txt

Gemini reads the screen, clicks and types until the task is done.

### How Gemini "sees" the screen

Testing showed that **Gemini does not see images returned by MCP tools** (five ways tried; see [docs/FINDINGS.md](docs/FINDINGS.md), in Chinese). So there are two ways to see:

1. **Screen as text (default, after every action)**
   - **UI Automation** lists buttons, fields, menus and list items with their names, values, states and positions.
   - **Windows' built-in OCR** adds text that UI Automation misses, such as text in web pages and images.
   - Every item gets a number `[n]` and coordinates. Gemini clicks by number, visible text or coordinates.
2. **Real screenshots (on request, the `look` tool)**: Gemini *can* see images pasted into its own chat. When the model calls `look`, it ends its turn. The Gemini window on the PC then finds that chat, pastes an annotated screenshot (numbered items, pixel rulers) and sends it. The model continues with the picture in its next turn. This covers icons, colours, layouts, canvases and anything else text can't describe.

### Tools

| Tool | What it does |
|---|---|
| `observe` | Lists open windows, plus the controls and text of the current window, numbered with coordinates |
| `click` | Clicks `[n]`, visible text or x/y; right-click and double-click too |
| `type_text` | Types text (any language), optionally into a field first, optionally pressing Enter or replacing what is there |
| `press_keys` | Shortcuts such as `ctrl+s`, `alt+tab`, `win+r` |
| `scroll` / `drag` | Scrolls and drags |
| `open_app` | Opens a Start-menu app, command, file path or URL |
| `switch_window` | Brings a window to the front |
| `look` | Screenshots the window or the whole screen, numbers it and pastes it into the Gemini chat; a covered window is captured on its own |
| `do_steps` | Several actions in one call (up to 25), e.g. `["click [12]", "type_enter Beijing", "keys ctrl+s"]`; stops early when a new window or dialog appears |

Every action returns a description of the screen after it. Each tool call takes a round trip through Google's cloud (a few seconds), so batching predictable steps with `do_steps` is much faster.

### Install

You need Windows 10/11, Python 3.12, and the Gemini desktop app with "Connected apps → + Custom" in its settings.

```powershell
git clone https://github.com/violet4310/gemini-desktop-superpowers.git
```

```powershell
cd gemini-desktop-superpowers
```

```powershell
python -m venv .venv
```

```powershell
.\.venv\Scripts\pip install -r requirements.txt
```

**Public tunnel.** Gemini's tool calls come from Google's cloud, so the server needs an https address. Pick one:

- **ngrok (recommended, fixed address)**:
  1. Create a free account and put `ngrok.exe` in `tools\ngrok\`.
  2. Run `scripts\set_ngrok_token.ps1` and paste your authtoken (it is not shown).
  3. Write your free ngrok domain (like `xxx.ngrok-free.dev`) into `ngrok-domain.txt` in the project folder.
- **Cloudflare quick tunnel**: put `cloudflared.exe` in `tools\`. No account is needed, but the address changes on every restart, and you have to add the app in Gemini again each time.

### Run

```powershell
powershell -ExecutionPolicy Bypass -File .\start.ps1
```

It prints `Custom app address for Gemini: https://…/mcp` and also writes it to `state\address.txt`. If the tunnel or the server stops, it restarts them.

Optional: start it in the background whenever you sign in to Windows:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install_autostart.ps1
```

### Add it to Gemini

1. In the Gemini app open Settings → Connected apps → **+ Custom**, enter the address, tick the risk notice and connect.
2. Accept the Google account page. On ngrok's free plan you also see a notice page; click Visit Site.
3. **Approve on the PC**: a Yes/No box appears on screen. Then save.
4. Open the app's details page and set the write/delete group to "Allow". This sets every tool at once, so Gemini doesn't ask before each step. When a tool's definition changes, Gemini resets that tool to "Always ask", and you need to set it again.

### From your phone, with the lid closed

The model runs in Google's cloud and calls this PC directly, so tasks started from Gemini on your phone work too (same account, synced chats).

- Reading the screen and every action work without the Gemini window on the PC.
- `look` needs the Gemini app open on the PC (minimised is fine), with nothing unsent in its input box.
- Using `look` from the phone:
  1. Gemini calls `look` and ends its reply with a sentence containing "截图码 XXXXXX".
  2. Within about half a minute, the Gemini app on the PC posts the screenshot into the same chat as a new message (in your name).
  3. Gemini sees the screenshot and continues by itself.
- How the PC finds that chat, in one pass of about a minute at most:
  1. The open chat.
  2. The top pinned chat and the top other chat (the chat in use moves to the top of its part of the list), plus Gemini's own search for the code. This step runs again 15 s later.
  3. If that fails, it refreshes the chat list once and opens every listed chat once.
- A screenshot only ever goes into the chat that shows its code. If none does, nothing is posted, and the next tool result tells Gemini to read the screen as text (observe) instead.
- To run a laptop with its lid closed: on AC power, set "When I close the lid" to "Do nothing". Without an external monitor, a virtual display driver keeps the desktop alive.

### Security

This server controls your computer. Treat it that way.

- **Sign-in required**: every request needs an OAuth token. A new client can only be approved by someone **at this PC** clicking Yes; nobody on the internet can approve themselves. Tokens are stored only as hashes in `state\auth.json`; delete that file to sign out every client.
- **Pause any time**: press `Ctrl+Alt+End` or move the mouse to the top-left corner of the main screen. Press `Ctrl+Alt+End` again to resume.
- **Admin prompts (UAC) and the lock screen** sit on Windows' secure desktop, which no program can see or click: only you can answer Yes or No. While one is open, every tool result tells Gemini to ask you to answer it.
- **Gemini's own window is off limits**, so the model cannot approve its own tool calls. The sign-in approval box is off limits too.
- **No passwords**: typing into a password field is refused, and typing stops at once if the focused window changes.
- **Screenshot scope**: `look` captures the current window unless the model asks for the whole screen. Screenshots end up in your Gemini chat history. The limit is 30 every 10 minutes.
- **Logs and private files**: every action is logged in `state\actions.log`. `state\`, `ngrok-domain.txt` and `tools\` are git-ignored; never commit or share them.
- **Keep your tunnel address private**: it is the way into this PC.

### gsa: a command line for the Gemini desktop app (optional)

`gsa` (Gemini SubAgent) sends a question to the Gemini desktop app from the command line. It waits for the answer, prints it, and saves a copy under `state\ask\`.

It drives the real app: same account, same quota. It uses UI Automation to find the input box, pastes the question, presses Enter and reads the reply. Other agents, such as Claude Code, can use it to hand work to Gemini.

**On a Mac, see [mac/README.md](mac/README.md#english)**: it is a separate Swift version with its own setup and options. The rest of this section is about Windows.

Add `bin` to your user PATH, then use it from any new terminal:

```powershell
[Environment]::SetEnvironmentVariable("Path", [Environment]::GetEnvironmentVariable("Path", "User") + ";" + (Resolve-Path .\bin), "User")
```

```powershell
gsa --new "question"
```

```powershell
gsa --task Desktop --cleanup "Read the README of some folder on the Desktop and sum it up in three points"
```

Options:

- `--new`: start a new chat.
- `--task FOLDER`: use task mode; Gemini reads a folder you have connected in the app.
- `--mode NAME`: pick a model; `--modes` lists them (names as shown in the app).
- `--file PATH`: append a file's text to the question. Give `-` as the question to read it from stdin.
- `--cleanup`: delete the chat once the reply is read.
- `--delete-chat TITLE`: delete a chat by its title.
- `--timeout SECONDS`: how long to wait for the reply. The default is 3600 (1 hour); `0` means no limit. After a timeout Gemini may still be working, and the chat stays open in the Gemini window.

The Gemini window comes to the front for about a second while the question is pasted, then the previous window comes back.

Notes:

- After long use Gemini may cover its window with a "休息一下" (take a break) reminder. `gsa` and `look` close it ("知道了"). If the chat search panel is open, `gsa` closes it first.
- In the background, Gemini sometimes stops updating its page, most often while another window (a maximized browser, say) covers it completely. The answer is ready but never shows. If the answer has not changed for 15 s while `gsa` waits, it brings Gemini to the front, moves the mouse over it for a moment, then gives the focus and the mouse back. It does this only when no tool call is running and there has been no keyboard or mouse input for 10 s, so neither Gemini's work nor your typing is interrupted.
- In PowerShell, don't put Chinese curly quotes (“”) in the question: PowerShell treats them as string quotes and splits the question. Use 「」, or put the question in a file and pass `--file`.
- Windows PowerShell 5.1 pipes text to programs as ASCII, which turns Chinese into question marks. Before `... | gsa -`, run `$OutputEncoding = [System.Text.UTF8Encoding]::new($false)`. If a question arrives as a row of question marks, `gsa` refuses to send it.
- Tested on 2026-12-20: **use task mode** (`--task`). In task mode Carbon, Neon and 氦 all operated the computer correctly. Normal chats were unreliable:
  - Carbon sometimes refused even "what is 1 + 1".
  - Neon and Carbon replaced answers about desktop-automation code with a canned "I'm just a language model" reply.
  - 氦 occasionally said it had no tools.

### Bench

`bench/` holds 16 tasks: web pages, Windows apps, one across apps, and one app that exposes nothing to UI Automation. They go to Gemini through gsa and are scored from the data the page received, the files and the window contents, not from what Gemini says.

```powershell
.venv\Scripts\python.exe bench\bench.py --list
.venv\Scripts\python.exe bench\bench.py --mode Neon
```

A run uses the real mouse and keyboard and takes about 45 minutes, so leave the PC alone meanwhile. The prompts are in Chinese. Result with Neon on 2026-12-22: 15/16 on the first pass. The Paint task failed because of a bug in this project and passed after the fix. Most tasks ran only once, at 2 min 40 s on average.

### Known limits

- Every tool call goes through Google's cloud, so each step takes a few seconds. The model sometimes thinks for a minute or two before it starts.
- Each `look` adds a chat turn (about 10–30 s), so text is the default.
- Windows that run as administrator refuse simulated input (Windows UIPI).
- OCR sometimes misreads characters, so clicking by text allows small mismatches.
- After each step, `do_steps` watches for a fixed time that depends on the action: 1.5 s after shortcuts and Enter, 0.6 s after clicks. If a new window or dialog appears in that time, it stops. A window that appears later than that can slip through.
- `gsa` depends on the Gemini app's UI. It was tested with version 1.29.2 in the Chinese UI and may need changes after a redesign.

### Files

| Path | Contents |
|---|---|
| `gcu/server.py` | MCP server and tool definitions |
| `gcu/desktop.py` | Observation, target lookup and actions (one worker thread) |
| `gcu/observe.py` | UI Automation, OCR and screen capture |
| `gcu/vision.py` | `look`: capture, annotate, paste into the Gemini chat |
| `gcu/winapi.py` | DPI, SendInput, window management, pause switch |
| `gcu/auth.py`, `gcu/approve.py` | OAuth and on-PC approval |
| `gcu/apps.py` | Finding and starting programs |
| `gcu/ask.py`, `bin/gsa.cmd` | The `gsa` command (Windows) |
| `mac/` | The `gsa` command (macOS, Swift) |
| `gcu/probe.py` | Experiments on passing images (only with `GCU_PROBE=1`) |
| `start.ps1` | Starts the tunnel and server and restarts them if they stop |
| `scripts/` | ngrok token setup, sign-in autostart, local test scripts |
| `docs/FINDINGS.md` | Test results for Gemini custom apps (Chinese) |

## License

[MIT](LICENSE) © violet4310
