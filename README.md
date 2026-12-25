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
                                                              └─ act:             UI Automation / window messages, or SendInput mouse / keyboard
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
   - **Windows 自带 OCR** 补上控件树里没有的文字，比如网页、图片里的字。它会漏掉一部分短词（按钮上的字、表格的行号），所以漏掉的地方会剪下来拼成一张图，再读一到两遍。
   - **多行文本框**（编辑器、日志、网页里的文本框）和终端直接取原文，一行一行列出，不靠 OCR 认字。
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
| `do_steps` | 一次调用连做多步（最多 25 步），如 `["click [12]", "type_enter 北京", "keys ctrl+s"]`；`hover [5]` 让鼠标停在某处，展开悬停菜单；弹出新窗口就提前停下 |

每个操作都会返回操作后的新画面描述。每次工具调用都要绕 Google 云端走一趟（几秒），所以能预判的几步用 `do_steps` 一次做完会快很多。

### 在后台工作：窗口可以被盖住，也可以最小化

有人在用电脑时，Gemini 在后台操作它自己的窗口，不抢焦点，也不动鼠标。“有人在用”是指最近十分钟里有人动过鼠标或键盘，或者正在放视频、开会、全屏运行程序。

- **看不见，也碰不到**：它要用的窗口如果被盖住或最小化了，就以全透明的状态工作，鼠标能直接穿过去；它自己新开的程序也一样。你从任务栏或用 Alt+Tab 打开这个窗口，它马上变回普通窗口。两分钟没用到，它也会变回去，原来最小化的会重新最小化。
- **不用真鼠标和真键盘**：点击、打字、快捷键、菜单、滚动和拖动（在画布上画、拖滑块、框选文字和单元格），都通过控件自己的功能（UI Automation）或发给窗口的消息完成。
- **少数动作要借用一下**：先等你停手，再借用焦点或鼠标，一般 0.5～2 秒，做完马上还给你。包括：
  - 系统自带的拖放：网页里可以拖走的卡片、在两个窗口之间拖文件（在资源管理器里把文件拖进文件夹不用借）；
  - 只认真鼠标的程序（多数游戏）、自己画菜单栏的程序的菜单（Tk）；
  - 你也在用同一个浏览器时，浏览器自己的收藏夹、历史记录、下载和开发者工具；
  - 微软 Office 里带 Ctrl 的组合键（WPS、终端和控制台窗口不用借）。
- **你们用同一个浏览器也行**：它趁你打字停顿、没按着鼠标的时候才动，你的网页不会失去焦点。这时它要打开的网址，会放进它自己那个窗口的新标签页。Edge 和 Chrome 都试过；Firefox 不行，被挡住时它不交出界面上的控件。
- **剪贴板**：两边复制的内容是分开的。Gemini 粘贴的总是它自己复制的东西；粘贴之后约 20 秒，你原来的内容就回到剪贴板。你中途复制的也不受影响。它只复制、不粘贴时，内容会留在剪贴板里给你用。贴长文字、截图，或者往聊天框里填几行字时，只借用一下，马上还原，不会出现在剪贴板历史（Win+V）里。

没人在用电脑时，用真鼠标和真键盘，因为这样最可靠。

想固定用哪一种，就在 `state\background.txt` 里写 `always`（总是后台）或 `never`（总是真鼠标），删掉文件就恢复自动。改完立刻生效，不用重启。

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

模型在 Google 云端运行，工具调用由云端直接发到这台电脑，所以在手机上的 Gemini 里布置任务也可以（同一账号、对话同步）。文字读屏和所有操作不依赖电脑上的 Gemini 窗口；`look` 截图要用电脑上的 Gemini 窗口，它被盖住、最小化或者关掉了都行，只是输入框里不要留着没发的字。

在手机上用 `look` 时的流程：

1. Gemini 调用 `look` 后，会用一句带"截图码 XXXXXX"的话结束回答。
2. 等十几秒到一分钟，电脑上的 Gemini 会把截图作为一条新消息（以你的名义）发进同一个对话。
3. Gemini 看到截图后自己接着做。

电脑端找这个对话，按下面的顺序只找一遍，最多一分钟左右：

1. 先看当前打开的对话；
2. 再看置顶的第一个和普通的第一个对话（正在用的对话会排到它那一组的最前面），并用 Gemini 自带的搜索查截图码；15 秒后再这样找一次；
3. 还找不到，就刷新一次对话列表，再看每一组最前面的 3 个对话。

截图只会贴进显示了截图码的那个对话；找不到就什么都不贴，窗口回到原来打开的对话，下一次工具调用会告诉 Gemini 改用文字读屏（observe）。你正在用 Gemini 窗口时，它不会切换对话。笔记本合盖运行：插电时把"合上盖子"设成"不采取任何操作"；没有外接屏时可以用一个虚拟显示器驱动，保证桌面还在。

### 安全

这个服务器能操作你的电脑，请认真对待。

- **必须登录**：每个请求都要带 OAuth 令牌。新客户端关联时，必须有人**在这台电脑上**点"是"批准，外网无法自行批准。令牌只以哈希形式保存在 `state\auth.json`，删掉这个文件即可让所有客户端失效。
- **随时暂停**：按 `Ctrl+Alt+End`，或把鼠标移到主屏左上角；再按 `Ctrl+Alt+End` 恢复。
- **管理员确认（UAC）和锁屏**：这类窗口在 Windows 的安全桌面上，程序看不到也点不了，只能你自己点"是"或"否"。窗口开着时，Gemini 每次调用工具都会收到提示，让它请你去处理。
- **不许操作 Gemini 自己的窗口**（防止它替自己点"允许"），也不许点登录批准框。
- **不输入密码**：焦点在密码框时拒绝输入。输入过程中窗口焦点一变就立即停止。
- **截图范围**：`look` 默认只截当前窗口；画面较大时，会多附几张局部放大图，让 Gemini 看清小字。截图会进入你的 Gemini 对话记录；10 分钟最多 30 张。
- 所有操作记录在 `state\actions.log`。`state\`、`ngrok-domain.txt`、`tools\` 都在 `.gitignore` 里，不要把它们提交或分享出去。
- 你的隧道地址就是这台电脑的入口，不要公开它。

### gsa：Gemini 桌面端命令行，把 Gemini 当子 agent（可选）

`gsa`（Gemini SubAgent）从命令行给电脑上的 Gemini 桌面端发问题，等它答完，把回答打印出来（也存进 `state\ask\`）。它操作的就是 Gemini 桌面端本身：同一账号、同样的额度，用 UI Automation 填好问题、按下发送、读出回答。别的 agent（比如 Claude Code）可以借它把活交给 Gemini。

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
- `--cleanup` 读完回答就删掉这个对话，窗口回到原来打开的对话和原来的模型。只删这次提问新建的对话，按编号认；原来就有的对话绝不会删
- `--chat 编号` 在以前的对话里接着问（编号在提问后打印出来，形如 `[chat: 1a2b…]`；也可以写网址或标题）
- `--delete-chat 编号` 删掉一个对话，也可以写网址或标题；有几个对话标题相同时不删，会列出它们的编号
- `--allow-remote` 允许 Gemini 用它的云端电脑运行代码。任务模式下，Gemini 有时会在回答中途问能不能这样做；不加这个选项，`gsa` 就替你选“不允许”，Gemini 会换别的办法。加上以后，它读到的文件内容可能会传到那台云端电脑上（在 Google，能联网）
- `--timeout 秒数` 最多等多久，默认 3600（1 小时），`0` 表示不限时；超时后 Gemini 可能还在做，对话会留在 Gemini 窗口里
- Gemini 用久了会弹出"休息一下"提醒盖住整个窗口，`gsa` 和 `look` 会自动点"知道了"；聊天搜索面板开着时，`gsa` 会先关掉它
- **全程在后台**：`gsa` 不动鼠标和键盘，也不抢焦点。Gemini 的窗口可以被盖住、最小化，也可以关掉（留在托盘里）。Gemini 完全没启动时，`gsa` 会启动它，这时窗口可能闪一下（约 0.15 秒）
- `gsa` 跑的时候，可以打开 Gemini 的窗口看进度，也可以切到别的对话：它只读自己那个对话的回答，等你用完窗口再切回去。但不要在它的对话里打字
- 任务里 Gemini 要看截图（`look`）时，`gsa` 会等截图送到，再等最终回答
- Gemini 答完时，Windows 可能弹出它自己的通知，不想看到的话，在 设置 → 系统 → 通知 里关掉 Gemini 的通知
- 输入框里有没发出去的草稿时，`gsa` 会停下，不覆盖它（`--new` 和 `--task` 会先开新对话）
- 在 PowerShell 里，问题里不要用中文双引号“”（PowerShell 会把它当成字符串的引号，把问题拆开），可以用「」，或者把问题放进文件用 `--file`
- Windows PowerShell 5.1 往程序传管道数据默认用 ASCII，中文会变成问号。用 `... | gsa -` 之前先运行 `$OutputEncoding = [System.Text.UTF8Encoding]::new($false)`；`gsa` 发现问题变成一串问号时会拒绝发送
- 实测（2026-12-20）：**建议用任务模式**（`--task`），Carbon、Neon、氦都能正常操作电脑。普通对话里不稳定：Carbon 有时连"1 加 1 等于几"都拒答，Neon 和 Carbon 遇到电脑自动化代码会把回答换成"我只是一个语言模型…"，氦偶尔会说"没有可用的工具"

### 测试题（bench）

`bench/` 里有两套题，都通过 gsa 交给 Gemini，都按实际结果判分（网页收到的数据、文件内容、窗口里的数字），不看 Gemini 自己怎么说：

- `bench.py`：16 道操作题，有网页、Windows 软件、跨应用，还有一个读屏接口读不到内容的程序；
- `work.py`：9 个更像日常工作的任务：改代码修 bug、整理数据、查资料、按网页明细填报销单、做表格、写通知、做幻灯片、在终端里干活、查网站。其中几个要用 WPS 或微软 Office。

```powershell
.venv\Scripts\python.exe bench\bench.py --list
.venv\Scripts\python.exe bench\bench.py --mode Neon --behind
.venv\Scripts\python.exe bench\work.py --behind
```

`--behind` 会放一个代表“正在用电脑的人”的窗口盖住整个屏幕，Gemini 在它后面干活，并记下这个窗口有多久不在最前面或收不到键盘。要先在 `state\background.txt` 里写 `always`。不加 `--behind` 时，如果没人在用电脑，就用真鼠标和真键盘，期间不要动电脑。

2026-12-25 用 Neon 测了两轮，每轮 23 个任务（14 道操作题加 9 个工作任务），一轮在后台，一轮用默认的自动模式，全部通过。操作题平均约 100 秒一题，工作任务 1～7 分钟一个。后台那一轮里，除了拖卡片和移动文件两题，前面的窗口几乎没有离开过焦点（最多 0.02 秒）；这两题改进后重测，分别是 1.3 秒和 0 秒。另外两题要用记事本，这次没有跑。每个任务只跑了几遍，所以这不是成功率。细节见 [docs/FINDINGS.md](docs/FINDINGS.md)。

### 已知限制

- 每次工具调用都经过 Google 云端，单步有几秒延迟；模型有时会先思考一两分钟。
- `look` 每用一次就多一轮对话（约 10～30 秒），所以平时用文字读屏。
- 以管理员身份运行的程序（任务管理器、注册表编辑器、多数安装程序），Windows 不让普通程序读它窗口里的控件，也不让点击和打字（UIPI）。工具会马上告诉 Gemini，让它换个办法，或者请你来做这一步。
- 后台工作时，有两种情况还是看得见：WPS 这类程序的菜单和提示放在所有窗口的最底层，那个位置要是没有别的窗口盖着，会露在桌面上；WPF 程序不接受透明，它的窗口、菜单和对话框只能放到别的窗口后面。
- 有的程序会自己跳到最前面，比如刚打开时，或者资源管理器粘贴文件之后。它会在几十毫秒内被送回去，正好在这一瞬间打的字可能丢掉。
- 后台工作不是隔离：Gemini 和你用的是同一个桌面、同一批文件。
- OCR 偶尔认错字，按文字点击时允许少量误差。
- `do_steps` 每步之后按动作类型盯一段固定时间（快捷键、回车之后 1.5 秒，点击 0.6 秒），这段时间内弹出新窗口或对话框就停下；比这更慢才弹出的窗口可能拦不住。
- `gsa` 依赖 Gemini 桌面端的界面结构（当前测试版本 1.29.3，中文界面），界面改版后可能需要调整。

### 文件

| 路径 | 内容 |
|---|---|
| `gcu/server.py` | MCP 服务器和工具定义 |
| `gcu/desktop.py` | 观察、目标定位和各项操作（单一工作线程） |
| `gcu/observe.py` | UI Automation、OCR 和截图 |
| `gcu/vision.py` | `look`：截图、标注、贴进 Gemini 对话 |
| `gcu/winapi.py` | DPI、SendInput、窗口管理、暂停开关 |
| `gcu/auth.py`、`gcu/approve.py` | OAuth 和本机批准 |
| `gcu/background.py` | 不动鼠标、不抢焦点的后台操作 |
| `gcu/unseen.py` | 让被盖住、最小化的窗口在看不见的状态下照常工作 |
| `gcu/clipboard.py` | 和你共用剪贴板：两边复制的内容分开，用完放回你的 |
| `gcu/files.py` | 在资源管理器里把文件拖进文件夹，不用鼠标 |
| `gcu/menus.py` | 读出并使用老式菜单栏和右键菜单，窗口不用到前台 |
| `gcu/reading.py` | 找出 OCR 漏掉的字再读一遍，改正常见的认错 |
| `gcu/console.py` | 把按键直接写进老式控制台窗口（cmd、PowerShell） |
| `gcu/apps.py` | 查找和启动程序 |
| `gcu/ask.py`、`bin/gsa.cmd` | `gsa` 命令（Windows） |
| `mac/` | `gsa` 命令（macOS，Swift） |
| `gcu/probe.py` | 图片传递方式的实验工具（`GCU_PROBE=1` 时才启用） |
| `start.ps1` | 启动隧道和服务器，并在它们停掉时重启 |
| `scripts/` | 设置 ngrok 令牌、开机自启、本地测试脚本 |
| `bench/` | 测试题：`bench.py`（操作）、`work.py`（工作任务） |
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
   - **Windows' built-in OCR** adds text that UI Automation misses, such as text in web pages and images. It leaves out some short words (on buttons, row numbers of a sheet), so the places it missed are cut out, put together in one picture and read again, up to twice.
   - **Text boxes with several lines** (editors, logs, text areas of web pages) and terminals are listed line by line, word for word, without relying on OCR.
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
| `do_steps` | Several actions in one call (up to 25), e.g. `["click [12]", "type_enter Beijing", "keys ctrl+s"]`; `hover [5]` rests the mouse on something, for menus that open that way; stops early when a new window or dialog appears |

Every action returns a description of the screen after it. Each tool call takes a round trip through Google's cloud (a few seconds), so batching predictable steps with `do_steps` is much faster.

### In the background: its windows may be covered or minimized

While somebody uses the computer, Gemini operates its own windows in the background, without the focus and without your mouse. "Somebody" means that the mouse or the keyboard was touched within the last ten minutes, or that a video, a meeting or a full-screen program is running.

- **Out of sight and out of the way**: a window that is covered or minimized works fully transparent, and the mouse passes through it. The same goes for programs that Gemini opens itself. Open such a window from the taskbar or with Alt+Tab and it is a normal window again at once. It also becomes one after two minutes without use, and goes back to being minimized if it was before.
- **No real mouse or keyboard**: clicks, typing, shortcuts, menus, scrolling and dragging (drawing on a canvas, moving a slider, selecting text or cells) go through the controls' own functions (UI Automation) or through messages sent to the window.
- **A few actions borrow them**: Gemini waits until you pause, borrows the focus or the mouse for 0.5 to 2 seconds as a rule, and gives it back right after. These are:
  - Windows' own drag and drop: cards that can be dragged on a web page, files from one window to another (files onto a folder within File Explorer don't need it);
  - programs that only believe the real mouse (most games), and the menus of programs that draw their own menu bar (Tk);
  - while you use the same browser: its favourites, history, downloads and developer tools;
  - combinations with Ctrl in Microsoft Office (WPS Office, Windows Terminal and console windows don't need it).
- **You can both use the same browser**: Gemini acts while you pause in typing and hold no mouse button, and your page keeps the focus. An address it opens then goes to a new tab of its own window. Tried in Edge and Chrome. Firefox doesn't work this way: it doesn't expose its controls while other windows cover it.
- **Clipboard**: what you copy and what Gemini copies are kept apart. Gemini only pastes what it copied itself, and about 20 seconds after that your own things are back on the clipboard. What you copy in the meantime stays. If Gemini copies something and doesn't paste it, it stays on the clipboard for you. Pasting a long text or a screenshot, or filling a chat box with several lines, borrows the clipboard only for a moment, and that doesn't show up in the clipboard history (Win+V).

When nobody is using the computer, the real mouse and keyboard are used, because that is the most reliable way.

To fix one way, write `always` (always in the background) or `never` (always the real mouse) into `state\background.txt`; delete the file to go back to automatic. It takes effect at once, without a restart.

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
- `look` uses the Gemini window on the PC. It may be covered, minimized or closed, but its input box must not hold anything unsent.
- Using `look` from the phone:
  1. Gemini calls `look` and ends its reply with a sentence containing "截图码 XXXXXX".
  2. Within about half a minute, the Gemini app on the PC posts the screenshot into the same chat as a new message (in your name).
  3. Gemini sees the screenshot and continues by itself.
- How the PC finds that chat, in one pass of about a minute at most:
  1. The open chat.
  2. The top pinned chat and the top other chat (the chat in use moves to the top of its part of the list), plus Gemini's own search for the code. This step runs again 15 s later.
  3. If that fails, it refreshes the chat list once and opens the first three chats of each part.
- A screenshot only ever goes into the chat that shows its code. If none does, nothing is posted, the window goes back to the chat that was open, and the next tool result tells Gemini to read the screen as text (observe) instead.
- While you are using Gemini's window, it does not switch chats.
- To run a laptop with its lid closed: on AC power, set "When I close the lid" to "Do nothing". Without an external monitor, a virtual display driver keeps the desktop alive.

### Security

This server controls your computer. Treat it that way.

- **Sign-in required**: every request needs an OAuth token. A new client can only be approved by someone **at this PC** clicking Yes; nobody on the internet can approve themselves. Tokens are stored only as hashes in `state\auth.json`; delete that file to sign out every client.
- **Pause any time**: press `Ctrl+Alt+End` or move the mouse to the top-left corner of the main screen. Press `Ctrl+Alt+End` again to resume.
- **Admin prompts (UAC) and the lock screen** sit on Windows' secure desktop, which no program can see or click: only you can answer Yes or No. While one is open, every tool result tells Gemini to ask you to answer it.
- **Gemini's own window is off limits**, so the model cannot approve its own tool calls. The sign-in approval box is off limits too.
- **No passwords**: typing into a password field is refused, and typing stops at once if the focused window changes.
- **Screenshot scope**: `look` captures the current window unless the model asks for the whole screen. Large pictures come with enlarged parts, so that Gemini can read small text. Screenshots end up in your Gemini chat history. The limit is 30 every 10 minutes.
- **Logs and private files**: every action is logged in `state\actions.log`. `state\`, `ngrok-domain.txt` and `tools\` are git-ignored; never commit or share them.
- **Keep your tunnel address private**: it is the way into this PC.

### gsa: a command line for the Gemini desktop app (optional)

`gsa` (Gemini SubAgent) sends a question to the Gemini desktop app from the command line. It waits for the answer, prints it, and saves a copy under `state\ask\`.

It drives the real app: same account, same quota. It uses UI Automation to fill in the question, press send and read the reply. Other agents, such as Claude Code, can use it to hand work to Gemini.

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
- `--cleanup`: delete the chat once the reply is read, and show the chat and the model again that the window showed before. Only a chat that this question started is deleted, by its id; never one that was there before.
- `--chat ID`: go on in an earlier chat. The id is printed after a question was sent, as `[chat: 1a2b…]`; an address or a title works too.
- `--allow-remote`: let Gemini run code on its remote computer. In task mode Gemini sometimes asks for this in the middle of an answer. Without the option `gsa` declines, and Gemini finds another way. With it, what Gemini read from your files may go to that computer (at Google, with network access).
- `--delete-chat ID`: delete a chat; an address or a title works too. If several chats have that title, none is deleted, and their ids are listed.
- `--timeout SECONDS`: how long to wait for the reply. The default is 3600 (1 hour); `0` means no limit. After a timeout Gemini may still be working, and the chat stays open in the Gemini window.

Notes:

- After long use Gemini may cover its window with a "休息一下" (take a break) reminder. `gsa` and `look` close it ("知道了"). If the chat search panel is open, `gsa` closes it first.
- **Entirely in the background**: `gsa` does not touch the mouse, the keyboard or the focus. Gemini's window may be covered, minimized or closed (the app stays in the tray). If Gemini isn't running at all, `gsa` starts it, and its window may flash for about 0.15 seconds.
- While `gsa` is running you can open Gemini's window to watch, and even switch to another chat: `gsa` reads replies from its own chat only, and goes back to it when you are done with the window. Just don't type into its chat.
- When Gemini wants to see a screenshot during a task (`look`), `gsa` waits until it has arrived, and then for the final reply.
- When a reply is finished, Windows may show Gemini's own notification. You can turn Gemini's notifications off in Settings → System → Notifications.
- If the input box holds an unsent draft, `gsa` stops instead of overwriting it (`--new` and `--task` open a new chat first).
- In PowerShell, don't put Chinese curly quotes (“”) in the question: PowerShell treats them as string quotes and splits the question. Use 「」, or put the question in a file and pass `--file`.
- Windows PowerShell 5.1 pipes text to programs as ASCII, which turns Chinese into question marks. Before `... | gsa -`, run `$OutputEncoding = [System.Text.UTF8Encoding]::new($false)`. If a question arrives as a row of question marks, `gsa` refuses to send it.
- Tested on 2026-12-20: **use task mode** (`--task`). In task mode Carbon, Neon and 氦 all operated the computer correctly. Normal chats were unreliable:
  - Carbon sometimes refused even "what is 1 + 1".
  - Neon and Carbon replaced answers about desktop-automation code with a canned "I'm just a language model" reply.
  - 氦 occasionally said it had no tools.

### Bench

`bench/` holds two sets of tasks. Both go to Gemini through gsa, and both are scored from what is really there afterwards (the data a page received, the files, the window contents), not from what Gemini says:

- `bench.py`: 16 tasks that test the controls: web pages, Windows apps, one across apps, and one app that exposes nothing to UI Automation;
- `work.py`: 9 tasks that are closer to everyday work: fixing bugs in code, cleaning up data, looking things up, filling in an expense form from a web page, a spreadsheet, a letter, slides, work in a terminal, and searching a website. Some of them need WPS Office or Microsoft Office.

```powershell
.venv\Scripts\python.exe bench\bench.py --list
.venv\Scripts\python.exe bench\bench.py --mode Neon --behind
.venv\Scripts\python.exe bench\work.py --behind
```

`--behind` covers the whole screen with a window that stands for a person at work. Gemini works behind it, and the time that window is not in front or gets no keys is recorded. Write `always` into `state\background.txt` first. Without `--behind`, and with nobody at the PC, a run uses the real mouse and keyboard, so leave the PC alone meanwhile. The prompts are in Chinese.

Results on 2026-12-25 with Neon: two rounds of 23 tasks (14 control tasks and 9 work tasks), one in the background and one in the default automatic mode. All passed. A control task took about 100 seconds on average, a work task 1 to 7 minutes. In the background round, the window in front kept the focus almost all the time (0.02 seconds away at most), except in two tasks: dragging a card and moving files. Both were improved and run again: 1.3 and 0 seconds. Two more control tasks need Notepad and were not run this time. Each task ran only a few times, so this is not a success rate. Details (in Chinese): [docs/FINDINGS.md](docs/FINDINGS.md).

### Known limits

- Every tool call goes through Google's cloud, so each step takes a few seconds. The model sometimes thinks for a minute or two before it starts.
- Each `look` adds a chat turn (about 10–30 s), so text is the default.
- Programs that run as administrator (Task Manager, the Registry Editor, most installers): Windows lets normal programs neither read the controls in their windows nor click or type there (UIPI). Gemini is told so at once, so that it finds another way or asks you to do that step.
- Two things remain visible in background mode. Menus and hints of programs like WPS Office are put below all other windows, so they show on the desktop if nothing covers that place. WPF programs do not accept transparency, so their windows, menus and dialogs can only be put behind other windows.
- Some programs come to the front by themselves, for example when they have just opened, or File Explorer after files were pasted. They are sent back within some tens of milliseconds. A key pressed in that very moment can get lost.
- Working in the background is not isolation: Gemini uses the same desktop and the same files as you do.
- OCR sometimes misreads characters, so clicking by text allows small mismatches.
- After each step, `do_steps` watches for a fixed time that depends on the action: 1.5 s after shortcuts and Enter, 0.6 s after clicks. If a new window or dialog appears in that time, it stops. A window that appears later than that can slip through.
- `gsa` depends on the Gemini app's UI. It was tested with version 1.29.3 in the Chinese UI and may need changes after a redesign.

### Files

| Path | Contents |
|---|---|
| `gcu/server.py` | MCP server and tool definitions |
| `gcu/desktop.py` | Observation, target lookup and actions (one worker thread) |
| `gcu/observe.py` | UI Automation, OCR and screen capture |
| `gcu/vision.py` | `look`: capture, annotate, paste into the Gemini chat |
| `gcu/winapi.py` | DPI, SendInput, window management, pause switch |
| `gcu/auth.py`, `gcu/approve.py` | OAuth and on-PC approval |
| `gcu/background.py` | Acting in the background, without the mouse or the focus |
| `gcu/unseen.py` | Keeps covered and minimized windows working out of sight |
| `gcu/clipboard.py` | Shares the clipboard with you: keeps both sides' copies apart and puts yours back |
| `gcu/files.py` | Drops files on a folder in File Explorer without the mouse |
| `gcu/menus.py` | Reads and uses classic menu bars and context menus without bringing the window to the front |
| `gcu/reading.py` | Finds text that OCR left out, has it read again, and mends common mistakes |
| `gcu/console.py` | Writes keys straight into classic console windows (cmd, PowerShell) |
| `gcu/apps.py` | Finding and starting programs |
| `gcu/ask.py`, `bin/gsa.cmd` | The `gsa` command (Windows) |
| `mac/` | The `gsa` command (macOS, Swift) |
| `gcu/probe.py` | Experiments on passing images (only with `GCU_PROBE=1`) |
| `start.ps1` | Starts the tunnel and server and restarts them if they stop |
| `scripts/` | ngrok token setup, sign-in autostart, local test scripts |
| `bench/` | Test tasks: `bench.py` (the controls), `work.py` (everyday work) |
| `docs/FINDINGS.md` | Test results for Gemini custom apps (Chinese) |

## License

[MIT](LICENSE) © violet4310
