# Unreleased

### Chat usage statistics / 聊天用量统计

- Chat Provider 按上游请求尝试记录用量。`insert_provider_stat()` 和旧轮次统计表 `provider_stats` 进入弃用期。历史轮次继续计入 Token 总量，备份仍可导入和导出。
- Chat Providers record usage per upstream attempt. The legacy `insert_provider_stat()` method and `provider_stats` table are deprecated. Historical turn totals continue to contribute to token totals and remain supported in backups.
- 计划在至少一个稳定版本周期后迁移历史轮次汇总。迁移将保留 Token 总量和备份恢复能力，旧表将在验证跨版本升级与备份恢复后退场。
- Historical turn aggregates are planned for migration after at least one stable release cycle. The migration will preserve token totals and backup restore support. Retirement of the legacy table follows verification of direct upgrades and backup restores.

- QQ 官方适配器移除「主动消息使用 Markdown」配置项：主动消息默认使用 Markdown，插件仍可通过 `MessageChain.use_markdown(False)` 强制纯文本。
- QQ Official: remove the `use_markdown` platform option. Proactive messages now default to Markdown; plugins can still force plain text with `MessageChain.use_markdown(False)`.

- The plugin marketplace's Category dropdown moves to an expandable row of localized category filters with plugin counts. The row shows **All** and the total plugin count even when the selected source has no categories. Market installs save the category in the existing installation record.

- QQ Official: failed image uploads no longer log base64 payloads, avoiding dashboard freezes from oversized log entries. Retry attempts decrease from five to three, with one summary warning.

- Audio: Outbound voice messages no longer transcode MP3 payloads to WAV, which inflated base64 bodies by roughly 4.4x for long audio and could exceed platform frame limits; Satori and WebChat now derive the MIME type and file extension from the actual payload.

- Session waiters now wake their timeout task immediately when completed early, avoiding stale asyncio tasks for the remainder of the configured timeout.

- 「插件 → 管理行为 → 函数工具」现在只列出插件工具。Agent 运行时工具由配置文件的 AI 功能设置控制，MCP 工具可在「插件 → MCP」查看。
- Extensions → Handlers → Function Tools now lists plugin tools. Configure Agent runtime tools in the profile's AI capability settings and view MCP tools under Extensions → MCP Servers.

- WebUI 排队的提示条现在会按时自动关闭：前一条提示显示期间到达的提示不再一直停留到手动关闭。
- WebUI: a toast that is queued while another is shown now closes after its timeout instead of staying until closed by hand.

### ChatUI right panels / ChatUI 右侧面板

- ChatUI 右侧面板之间切换时只显示一个面板，不再出现离开和进入的两个面板并排；单独关闭面板仍有滑出动画。顶栏的面板按钮在面板打开时保持高亮。没有插件提供可选视图时，工作台不显示「＋」（视图列表加载失败时仍显示，以便重试）。
- ChatUI shows one right panel at a time while switching between them, instead of the leaving and entering panels side by side; closing a panel on its own still slides it out. A top bar panel button stays highlighted while its panel is open. The workbench hides **+** while no plugin offers a view (it stays if the view list fails to load, so you can retry).

### ChatUI history / ChatUI 历史记录

- 一轮回复只保存为一条历史记录：流式分段、工具调用和按钮卡片都更新同一条记录，刷新后不再拆成多个气泡（SSE 与 WebSocket 相同）。已拆开的旧记录不会合并。
- Each assistant turn is saved as one history record. Streamed segments, tool calls and button cards update the same record, so a reply no longer splits into several bubbles after a reload (SSE and WebSocket alike). Records split before this change are not merged.
- 工具调用在开始时就占好位置，结果到达后原地更新：中途保存不再把调用拆成两半，耗时正确，后面的按钮卡片也不会排到调用前面。
- A tool call takes its place when it starts and is completed in place when its result arrives, so mid-turn saves no longer split it, its duration is correct, and a later button card stays after it.
- 回复结束时仍未返回的工具调用标为「已中断，结果未知」（实时和刷新后一致），不再一直计时。
- A tool call still without a result when the reply ends is marked **Interrupted, result unknown**, live and after a reload, instead of showing a running timer.
- 同一轮里两段模型消息之间没有工具调用时，补一个段落分隔，避免文字连在一起；只作用于 WebChat，其他平台的输出不变。
- When two model messages in one turn follow each other without a tool call in between, WebChat inserts a paragraph break so the text does not run together. Other platforms are unchanged.
- 按钮回调的数据库读写在工作线程执行（所有平台共用）。回调写入成功后才发送按钮，过期一天以上的回调会从缓存和数据库中清理。
- Button callback database reads and writes run on worker threads across all platforms. Buttons are sent after registration commits, and callbacks expired for over a day are removed from the cache and database.
- 分块上传的清理任务在没有事件循环时不再留下未等待的协程。
- The chunked-upload cleanup task no longer leaves an unawaited coroutine when no event loop is running.

### ChatUI header / ChatUI 顶栏

- 双击 ChatUI 顶栏中间的对话标题即可在原处重命名当前对话（聚焦标题后按 Enter 或 F2 也可以）：回车或点别处保存，Esc 取消；只有项目标题、没有打开对话时，以及在模型配置页时不响应。
- Double-click the conversation title in the middle of the ChatUI header to rename the current conversation in place (or focus the title and press Enter or F2): Enter or clicking elsewhere saves, Esc cancels. A project-only title, or the title on the model provider pages, does nothing.

### Overview page / 总览页

- 欢迎 → 总览：保留 `/welcome` 地址，显示每日用量对比、系统状态和机器人错误详情。
- Welcome → Overview: Keep `/welcome` accessible and show daily usage comparisons, system status, and bot error details.
- 总览统计并入 `/api/v1/stats`，新增 `daily_usage` 与 `system`，移除开发阶段的 `/api/v1/stats/overview`。使用 `sections` 选择 `messages`、`daily_usage`、`process`、`system` 或 `instances`；省略时返回全部数据。旧接口 `/api/stat/get` 同样支持。
- Consolidate overview metrics into `/api/v1/stats`, adding `daily_usage` and `system` and removing the development-only `/api/v1/stats/overview`. Use `sections` to select `messages`, `daily_usage`, `process`, `system`, or `instances`; omit it for the full response. Legacy `/api/stat/get` also supports this parameter.

### Plugin AI documentation / 插件 AI 文档

- 调用 AI → AI：按模型、Agent、工具、会话与对话、其他拆分文档。多 Agent 编排归入构建自定义 Agent 的示例，人格管理归入其他；原 AI 地址保留为概览入口。
- Call AI → AI: Split the guide into Models, Agents, Tools, Sessions and Conversations, and Other APIs. Place multi-agent orchestration under custom Agent construction and persona management under Other APIs. Keep the original AI URL as an overview.

### Plugin view documentation / 插件视图文档

- 插件可视化视图、ChatUI 交互卡片 → 可折叠的「插件可视化视图」章节，按独立插件页面、消息交互组件、工作台页面组织教程；共享 Bridge API 和后端 Web API 单独列出。旧文档链接及章节锚点跳转到对应新页面。
- Plugin Views and ChatUI Cards → one collapsible Plugin Views section with standalone page, message component, and workbench tutorials, plus shared Bridge and backend Web API references. Previous document URLs and section anchors redirect to their new locations.

- 三类视图教程分别提供 Meme Manager 独立页面、阅读清单消息演示、上下文用量常驻工作台示例，并附实机截图及示例插件。
- Add target-specific examples: Meme Manager for standalone pages, an interactive reading list for messages, and a resident context-usage workbench, with screenshots and example plugins.

### Plugin view registration / 插件视图注册

- `Star.chatui_views` → `metadata.yaml` 的 `views`：默认标题和描述随声明保存，i18n 的 `views.<name>`（兼容 `pages.<name>`）按字段覆盖；没有翻译时回退到 metadata。旧的独立页面声明省略 target 时仍为 `plugin_page`。
- Move view declarations from `Star.chatui_views` to `metadata.yaml` under `views`. Keep default labels in metadata and override them with i18n `views.<name>` (legacy `pages.<name>` remains supported). Existing declarations without a target remain standalone `plugin_page` views.
- `chat_workbench` + `launcher=True` → `chat_workbench_with_launcher`：同一视图既能由消息或工具打开，也能从工作台「＋」打开。只由插件打开的视图继续使用 `chat_workbench`。
- Replace `chat_workbench` + `launcher=True` with `chat_workbench_with_launcher` for views that can open from messages/tools and from **+**. Keep `chat_workbench` for plugin-opened views without a launcher entry.

### ChatUI appearance / ChatUI 外观

- 桌面端可以拖动 ChatUI 侧边栏的右边缘调整宽度（200–480 px，默认 245 px），双击恢复默认；宽度保存在当前浏览器的 ChatUI 偏好中。
- On desktop, drag the right edge of the ChatUI sidebar to resize it (200–480 px, 245 px by default) and double-click to restore the default; the width is saved in this browser's ChatUI preferences.
- ChatUI 的模型按钮只显示模型名，不再显示提供商 ID；悬停显示完整的提供商 ID，菜单中仍按提供商列出。
- The ChatUI model button shows only the model name instead of the provider ID; hover to see the full provider ID, and the menu still lists entries by provider.

### Plugin list ordering / 插件列表排序

- 已安装插件列表：检测到有新版本的插件自动排在列表最前面，其余插件保持原有顺序；用户置顶的插件仍按置顶顺序排在更新分组之后。
- Installed plugins: entries with an available update are listed first, followed by user-pinned plugins in their pinned order and the remaining plugins in their original order.

### First-run onboarding / 首次使用引导

- 使用 DeepSeek 官方对话 API 时，首次引导可以复用 API Key，分别配置网页搜索和语音转文字。
- First-run onboarding can reuse an official DeepSeek chat API key to configure web search and speech to text independently.

- 消息平台步骤之后，可通过开关为默认配置文件启用 Agent 本机环境。
- After the messaging platform step, use the new switch to enable Agent access to the local environment in the default configuration profile.

- 新增首次使用引导（`/chat/onboarding`）：在原生 ChatUI 中确认使用须知，按「添加 AI 提供商 → 选择模型 → 测试模型」完成模型配置，再试聊并接入消息平台。仅在全新安装完成账户初始化后自动进入，已有配置、升级、重置密码和普通登录不会触发；仍可从「系统设置 → 维护 → 重新进入首次引导」手动打开。
- Add conversational first-run onboarding inside ChatUI (`/chat/onboarding`) with inline steps for the usage notice, adding an AI provider, choosing and testing a model, trying it in chat, and connecting a messaging platform. Triggered automatically only after account setup on a fresh installation; upgrades, existing configs, password resets, and ordinary logins skip it, while manual reentry remains available in Settings → Maintenance.

### Model requests / 模型请求

- OpenAI 兼容接口：只有报错明确表示模型不支持工具时，才去掉工具重试，同时去掉 `tool_choice`；警告中附带原始报错。其他和工具有关的错误（如工具参数结构不合法）不再被吞掉。
- OpenAI-compatible APIs: Retry without tools only when the error says the model does not support tools, and drop `tool_choice` together with the tools. The warning includes the original error. Other tool-related errors, such as invalid tool schemas, are no longer hidden.
- 上下文压缩按本次请求实际使用的模型查找上下文窗口；压缩前的用量以上一次请求上报的 Token 数为基准，加上之后新增消息的估算。
- Context compression looks up the context window of the model actually used for the request. Usage before compression starts from the tokens reported for the previous request and adds an estimate for messages added since.
- 当前模型不能接收音频且未开启语音识别时，模型会收到一条说明，提示用户开启语音识别或换用支持音频的模型，而不是只看到 `[Audio]`。
- When the current model cannot receive audio and speech recognition is off, the model receives a note asking it to tell the user to enable speech recognition or switch to an audio-capable model, instead of a bare `[Audio]` placeholder.
- 模型请求失败时附带稳定的错误代码：API 密钥被拒（401/403）为 `providerAuth`，额度或频率限制（429）为 `providerRateLimit`，模型需要 Responses 接口才能使用工具为 `providerToolsRequireResponses`，模型不存在（404）为 `providerModelNotFound`，其他仍为 `provider_error`。
- Failed model requests carry a stable error code: `providerAuth` for a rejected API key (401/403), `providerRateLimit` for quota or rate limits (429), `providerToolsRequireResponses` when the model needs the Responses API for tools, `providerModelNotFound` for an unknown model (404), and `provider_error` otherwise.
- ChatUI 报错卡片据此新增四种：API 密钥被拒、找不到模型、模型需要改用 OpenAI Responses 提供商类型才能调用工具（三者都带「配置模型」按钮），以及频率限制或额度用尽。
- ChatUI error cards use these codes for four new cases: a rejected API key, a model that is not found, a model that needs the OpenAI Responses provider type for tool calls (each with a **Configure models** button), and a rate limit or quota.
