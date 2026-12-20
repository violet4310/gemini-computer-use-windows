# Gemini 桌面端 自定义 MCP 应用 实测结论（2026-12-19）

环境：Gemini for Windows 1.29.2；早期验证用的最小 MCP 服务器（mcp 2.4.0，stateless streamable-http）经 cloudflared quick tunnel 暴露为 https。

## 已确认

| 项目 | 结果 |
|---|---|
| 添加自定义应用 | 可以。设置 → 个性化智能服务 → 已关联的应用 → "+ 自定义"，填 https URL，勾选风险确认后"关联"。无 OAuth 也能连。 |
| 谁来调用 | Google 云端（User-Agent `Google`，clientInfo `Gemini 1.0.0`，协议 `2025-11-25`），不是本机客户端。所以本地服务必须有公网 https。 |
| 工具同步 | 关联时同步一次；之后新增工具要打开该应用的详情页才会重新同步，否则模型说"没有这个工具"。 |
| 调用确认 | 每次调用弹"不允许 / 允许一次 / 始终允许"。 |
| 文字结果 | **能传到模型**。ping 返回 `pong 2026-12-19 21:23:05`，Gemini 原样输出。 |
| 图片结果（MCP ImageContent） | **被丢弃**。服务器发出 35 KB PNG，模型看到的结果是 `{}`。 |
| 延迟 | 点"允许一次"后到模型回答约 1～2 分钟。 |
| 回包格式 | 用 JSON 回包（`json_response=True`）成功；SSE 回包时两次都没拿到结果，原因未单独确认。 |

## 未确认 / 待测

- 只有 content 文本、没有 structuredContent 时，文字是否还能传到模型（`test_text_plain`）。模型看到 `{}` 暗示它可能只读 structuredContent。
- 把图片放进 structuredContent（`test_image_structured`）、EmbeddedResource、ResourceLink、URL 是否有任何一种能让模型"看到"图。
- Gemini 最后一次回答称"没有剩余的工具调用次数"，可能存在自定义工具调用次数限制，需要隔一段时间再测确认。
- 输入框里的"共享屏幕"按钮能否在一轮多次工具调用中持续给模型看屏幕。

## 对方案的影响

纯 MCP 截图回传这条路在 Gemini 桌面端走不通（图片被丢弃）。可选方向：

1. **文字观察**：服务端用 UI Automation 控件树 + Windows 自带 OCR，把"控件名/文字 + 坐标"作为文字返回，Gemini 按文字决定点击。不需要模型看图。
2. **原生看屏 + MCP 动手**：用 Gemini 自带的"共享屏幕"让模型看屏幕，MCP 只负责点击/输入。需先测共享屏幕是否每步刷新。
3. 两者结合。

## 补充实测（2026-12-20）

| 方式 | 结果 |
|---|---|
| EmbeddedResource（PNG blob） | 看不到。模型拿到的是一段 base64 文字。 |
| ResourceLink（https 图片地址） | 看不到。只剩 text 部分，Gemini 也没有去取图。 |
| structuredContent 里放 inline_data | 看不到。 |
| 直接把图片网址发给 Gemini | 看不到。Gemini 说无法打开外部图片网址，服务器也没有收到请求。 |
| 输入框"共享屏幕" | 能看到，但只是发送那一刻的一张静态截图，要人手动点。 |
| **把图片粘贴进 Gemini 输入框再发送** | **能看到**。随机 6 位数字读对了。 |

结论：图片只能通过 Gemini 对话本身送到模型。`gcu/vision.py` 的 `look` 就是这样做的：等 Gemini 答完当前一轮，把标注好的截图粘贴进对话并发送。实测两次，计算器和画图都成功了：读数、识别按钮颜色、在画布上画 X 后确认、点"不保存"。

其他：
- Gemini 回答时输入区有"停止回答"按钮，答完消失，用它判断一轮是否结束。
- 工具参数改动后，Gemini 会把该工具的权限重置成"始终询问"。
