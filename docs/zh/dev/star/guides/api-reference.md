---
outline: [2, 3]
---

# 插件 API 与版本速查

> 本页整理自 AstrBot `v4.30.4` 源码与变更日志，汇总全部 11 个 `astrbot.api.*` 公共模块、装饰器与过滤器、核心类与属性、消息组件、模型与决策服务、编程式 Agent 运行时、内置管理器、插件服务、插件 Web API 与平台适配器接口的签名、说明与引入版本。

## 一、核心插件能力与引入版本

下表按版本列出各主要插件能力的引入时间，便于查阅并在 `metadata.yaml` 的 `astrbot_version` 中声明兼容范围（PEP 440 格式，**不带 `v` 前缀**，如 `>=4.30.0`）：

| 引入版本 | 新增核心插件能力 |
| --- | --- |
| `3.4.0` | `@filter.command` / `command_group` / `regex` / `event_message_type` / `platform_adapter_type` / `permission_type`、`@filter.on_llm_request` / `on_decorating_result` / `after_message_sent` |
| `3.4.15` | `_conf_schema.json` 插件配置体系（`AstrBotConfig`） |
| `3.4.35` | `Star.terminate()`、`@filter.on_astrbot_loaded()` |
| `3.4.36` | `@session_waiter` / `SessionController` 多轮会话控制 |
| `3.5.3` | `StarTools.get_data_dir()`、`event.send_streaming()` |
| `3.5.12` | `context.register_web_api()` 插件动态 Web 路由 |
| `3.5.20` | 继承 `Star` 自动注册（不再需要 `@register`） |
| `4.0.0` | `context.get_platform_inst()`、`context.get_config(umo)`、`context.persona_manager`、配置 `_special` / `condition` |
| `4.5.7` | `context.llm_generate()`、`context.tool_loop_agent()`、`context.get_current_chat_provider_id()`、`@filter.llm_tool` `array[T]` |
| `4.9.2` | `Star` 内置 KV 存储（`put_kv_data` / `get_kv_data` / `delete_kv_data`）、`self.name`、配置 `slider` |
| `4.10.4` | 配置类型 `template_list` |
| `4.11.0` | `@filter.on_waiting_llm_request()` |
| `4.12.2` | `@filter.on_using_llm_tool()`、`@filter.on_llm_tool_respond()` |
| `4.13.0` | 配置类型 `file`（文件上传） |
| `4.14.0` | `context.cron_manager` 定时任务 |
| `4.17.5` | `@filter.on_plugin_error()` 异常拦截钩子 |
| `4.17.6` | `metadata.yaml` 的 `astrbot_version` 与 `support_platforms` 校验 |
| `4.18.2` | `@filter.on_plugin_loaded()`、`@filter.on_plugin_unloaded()` |
| `4.23.2` | `@filter.on_agent_begin()`、`@filter.on_agent_done()` |
| `4.24.2` | 插件内置 `skills/`、`.astrbot-plugin/i18n/`、`short_desc`、独立插件页面 `plugin_page`、`TextPart.mark_as_temp()` |
| `4.26.0` | `astrbot.api.web`（FastAPI 请求代理与响应助手）、`Platform.create_event()` 适配器事件钩子 |
| `4.26.8` | `self.logger` / `astrbot.api.logger` 分插件日志路由与分级、配置类型 `dict`（`DEFAULT_VALUE_MAP`，动态键保留自 `4.28.0`） |
| `4.27.3` | 异步获取 Provider 与启停工具（`get_using_*_provider_async` / `activate_llm_tool_async`） |
| `4.28.0` | 配置掩码密钥字段（`secret`） |
| `4.28.1` | `PermissionType.GROUP_ADMIN` / `SHARED_GROUP_ADMIN`、`event.untrack_temporary_local_file()` |
| `4.29.4` | 跨平台按钮 `ActionRow`/`Button` + `@filter.button_action()`、`context.decision` 决策服务 |
| `4.30.0` | 要求 Python `>=3.12`；公共导入收口（`astrbot.api.{agents,util,interactive_ui}`）、`context.agent.run_turn()`、`await context.get_locale()`、`context.conversations` 事件溯源、ChatUI 交互视图与工作台（`views` / `event.view_result()` / `@filter.ui_action()`）、统一 MCP 工具命名 `mcp__<server>__<tool>`、`metadata.yaml` `category` / `contributors` / `links` |
| `4.30.4` | 跨插件类型化服务（`context.service`、`@service_contract`、`@requires_services`、`ServiceRequirement`、`ServiceUnavailableError`）、`metadata.yaml` 版本化插件依赖 `dependencies`、`context.reload_star()`、`context.get_all_rerank_providers()`、`ViewSpec.icon` 侧栏自定义图标、配置 `_special` 新增 `select_provider_{embedding,rerank,decision}` |

## 二、已废弃接口与替代方案

| 已废弃接口 | 推荐替代方案 | 说明 |
| --- | --- | --- |
| `Star.__del__` | `async def terminate(self)` | 旧版析构清理钩子，已废弃 |
| `Context.activate_llm_tool` | `await context.activate_llm_tool_async(name)` | 同步启用函数工具（已废弃） |
| `Context.deactivate_llm_tool` | `await context.deactivate_llm_tool_async(name)` | 同步停用函数工具（已废弃） |
| `Context.get_using_provider` | `await context.get_using_provider_async(umo)` | 同步获取当前聊天模型 Provider（已废弃） |
| `Context.get_using_tts_provider` | `await context.get_using_tts_provider_async(umo)` | 同步获取当前 TTS Provider（已废弃） |
| `Context.get_using_stt_provider` | `await context.get_using_stt_provider_async(umo)` | 同步获取当前 STT Provider（已废弃） |
| `Context.get_platform` | `context.get_platform_inst(platform_id)` | 按平台类型获取适配器（`4.0.0` 起废弃） |
| `Context.register_llm_tool` | `@filter.llm_tool()` 或 `context.add_llm_tools()` | 函数式注册 LLM 工具（已废弃） |
| `Context.unregister_llm_tool` | `await context.deactivate_llm_tool_async(name)` | 注销 LLM 工具（已废弃） |
| `Context.register_commands` | `@filter.command()` | 函数式注册指令（`3.4.0` 起废弃） |
| `Context.register_task` | 在 `Star.initialize()` 中使用 `asyncio.create_task()` | 注册后台任务（已废弃） |
| `StarTools.activate_llm_tool` | `await StarTools.activate_llm_tool_async(name)` | 同步启用函数工具（已废弃） |
| `StarTools.deactivate_llm_tool` | `await StarTools.deactivate_llm_tool_async(name)` | 同步停用函数工具（已废弃） |
| `StarTools.register_llm_tool` | `@filter.llm_tool()` 或 `context.add_llm_tools()` | 委托给已废弃的 `context.register_llm_tool` |
| `StarTools.unregister_llm_tool` | `await StarTools.deactivate_llm_tool_async(name)` | 委托给已废弃的 `context.unregister_llm_tool` |
| `ConversationManager.update_conversation_title` | `await context.conversations.update_conversation(..., title=...)` | 更新对话标题（已废弃） |
| `ConversationManager.update_conversation_persona_id` | `await context.conversations.update_conversation(..., persona_id=...)` | 更新对话人格（已废弃） |
| `AstrMessageEvent.request_llm` | `context.llm_generate()` / `tool_loop_agent()` / `context.agent.run_turn()` | 旧式事件内构造 `ProviderRequest`（`4.14.1` 起标明过时） |
| `MessageChain.error` | `MessageChain.message()` | 追加错误文本（已废弃） |
| `astrbot.api.star.register` | 直接继承 `Star` 并提供 `metadata.yaml` | 旧版插件类装饰器（`3.5.20` 起已废弃） |
| `astrbot.api.event.CommandResult` | `MessageEventResult` | `MessageEventResult` 的历史兼容别名 |
| `astrbot.api.sp` | `self.put_kv_data()` / `get_kv_data()` / `delete_kv_data()` | 全局共享偏好存储 `SharedPreferences`，无插件隔离；插件私有状态请改用 `Star` 内置 KV |
| `astrbot.api.html_renderer` | `self.context.html_renderer` / `self.html_render()` / `self.text_to_image()` | 全局渲染器单例，源码已标注废弃 |
| `from astrbot.api.all import *` | 按需从 `astrbot.api.{star,event,agents,provider,platform,web,interactive_ui,util,message_components}` 导入 | `astrbot.api.all` 已滞后于子模块且未路由分插件 `logger` |
| `load_config` / `put_config` / `update_config` | `_conf_schema.json` + `AstrBotConfig` | 旧版文件配置接口（`astrbot/core/star/config.py`） |

## 三、公共导入模块地图（`astrbot.api.*` 全 11 个模块）

> 请始终优先从 `astrbot.api.*` 导入，避免直接依赖 `astrbot.core.*` 内部路径。下表列出全部 11 个公共模块及跳转章节，每一项导出都在对应章节提供详细说明。

| 模块 | 引入版本 | 用途 | 完整参考位置 |
| --- | --- | --- | --- |
| `astrbot.api` | `<=3.4.0` | 顶层公共入口：插件日志器、配置类、工具类型与装饰器 | 见下方「`astrbot.api` 顶层导出」 |
| `astrbot.api.star` | `<=3.4.0` | 插件基类 `Star`、上下文 `Context`、工具类 `StarTools` 与跨插件服务契约（`service_contract`、`requires_services`、`ServiceRequirement`、`ServiceUnavailableError`，`4.30.4` 起，另含已废弃 `register`，共 8 项） | 第六节 / 第十节 |
| `astrbot.api.event` | `<=3.4.0` | `AstrMessageEvent`、`MessageChain`、`MessageEventResult`、`EventResultType`、`ResultContentType`、`CommandResult` | 第六节 |
| `astrbot.api.event.filter` | `3.4.0` | 全部指令/过滤器装饰器、过滤器类与 16 类生命周期钩子装饰器（共 33 项） | 第五节 |
| `astrbot.api.message_components` | `<=3.4.0` | 全部 30 个消息段组件类（图文音视频、文件、按钮、交互视图、合并转发等） | 第七节 |
| `astrbot.api.interactive_ui` | `4.30.0` | 插件交互式视图声明与返回模型（`ViewSpec`、`ViewResult`） | 第七节 |
| `astrbot.api.provider` | `<=3.4.0` | 模型提供商基类、请求/响应与决策问题/答案模型（共 19 项） | 第八节 |
| `astrbot.api.agents` | `4.30.0` | 编程式 Agent 运行时、输入/输出组件、消息段、工具与运行时事件（共 74 项） | 第九节 |
| `astrbot.api.web` | `4.26.0` | 插件自定义 Web API 请求代理与响应构造助手（共 10 项） | 第十一节 |
| `astrbot.api.util` | `3.4.36` | 多轮会话等待器（`3.4.36` 起）与 `SessionFilter` / 路径助手（`4.30.0` 起补齐，共 6 项） | 第十一节 |
| `astrbot.api.platform` | `<=3.4.0` | 平台适配器开发基类、消息模型与注册装饰器（共 9 项，另重导出全部消息组件） | 第十二节 |

### `astrbot.api` 顶层导出全表（共 10 项）

| 导出符号 | 引入版本 | 状态 | 说明 |
| --- | --- | --- | --- |
| `logger` | `<=3.4.0` | 推荐 | 按调用方插件模块自动路由的插件日志器（`4.26.8` 起支持插件级分级；在 `Star` 内也可用 `self.logger`） |
| `AstrBotConfig` | `3.4.15` | 推荐 | 插件与系统配置字典包装类（支持自动按 schema 补默认值与持久化保存），详见第六节 |
| `llm_tool` | `<=3.4.0` | 推荐 | `@llm_tool()` 函数工具注册装饰器（等价于 `@filter.llm_tool()`），详见第五节 |
| `agent` | `4.0.0` | 暂不可用 → `agent-as-tool` | `@agent(name, instruction, tools=None, run_hooks=None)` 在 `v4.30.4` 因权限包装破坏 `HandoffTool` 分发且卸载时不会清理，请改用 `FunctionTool` + `context.tool_loop_agent()` 组合子 Agent |
| `FunctionTool` | `4.0.0` | 推荐 | 面向对象定义的函数工具基类（配合 `context.add_llm_tools()`，`call()` 自 `4.5.2`），详见第九节 |
| `ToolSet` | `4.0.0` | 推荐 | 函数工具集合（用于 `llm_generate` / `tool_loop_agent` / `AgentRuntime`），详见第九节 |
| `ToolExecResult` | `4.30.0` | 推荐 | `FunctionTool.call()` 的返回类型别名：`str \| mcp.types.CallToolResult` |
| `BaseFunctionToolExecutor` | `4.0.0` | 进阶 | 自定义工具执行器基类（仅用于直驱 `ToolLoopAgentRunner`；`context.tool_loop_agent()` 硬编码内置执行器，不接受该参数），详见第九节 |
| `html_renderer` | `<=3.5.0` | 已废弃 → `context.html_renderer` | 全局 HTML/文转图渲染器单例（源码已标废弃，常规插件请改用 `self.html_render()` / `self.text_to_image()` 或 `self.context.html_renderer`），详见第十节 |
| `sp` | `<=3.4.0` | 谨慎使用 | 全局 `SharedPreferences` 实例（无插件命名空间隔离，含 `session_get`/`session_put`/`global_get`/`global_put` 等）；插件私有数据请优先用 `Star.put_kv_data()` |

## 四、`metadata.yaml`、`_conf_schema.json` 与平台 ID 清单

### `metadata.yaml` 字段

| 字段 | 必填 | 类型 | 引入版本 | 说明 |
| --- | --- | --- | --- | --- |
| `name` | 是 | `str` | `<=3.4.0` | 插件唯一英文标识符（须为合法 Python 标识符且非关键字，不可含连字符 `-`），与 `author` 共同组成 `plugin_id` |
| `author` | 是 | `str` | `<=3.4.0` | 插件作者名（必填，请保持稳定） |
| `desc` | 是 | `str` | `<=3.4.0` | 插件详细描述（支持 Markdown，也兼容 `description` 别名） |
| `version` | 是 | `str` | `<=3.4.0` | 语义化版本号（如 `1.0.0`） |
| `repo` | 否 | `str` | `<=3.4.0` | 插件 Git 仓库地址（用于更新检查与市场发布） |
| `display_name` | 否 | `str` | `4.5.0` | 插件市场与 WebUI 展示名称 |
| `support_platforms` | 否 | `list[str]` | `4.17.6` | 声明支持的平台适配器 ID 列表（取自 `ADAPTER_NAME_2_TYPE`） |
| `astrbot_version` | 否 | `str` | `4.17.6` | 兼容的 AstrBot 版本范围（PEP 440，不含 `v` 前缀，如 `>=4.17.0`） |
| `short_desc` | 否 | `str` | `4.24.2` | 插件市场卡片上的一句话短描述 |
| `views` | 否 | `list[ViewSpec]` | `4.30.0` | 插件可视化视图声明（`plugin_page` / `chat_message` / `chat_workbench` / `chat_workbench_with_launcher`），兼容旧键 `pages` |
| `category` | 否 | `str` | `4.30.0` | 插件市场分类 ID（`utility` / `ai_context` / `entertainment` / `game` / `media` / `productivity` / `integration` / `platform_adapter` / `provider_adapter` / `other`） |
| `contributors` | 否 | `list[PluginContributor]` | `4.30.0` | 贡献者列表，每项含 `name` 及可选 `contact`（`email` / `homepage`，URL 须为 `https://`） |
| `links` | 否 | `dict` | `4.30.0` | 项目链接（`homepage` / `issues` / `documentation` / `community` / `funding`，均须为 `https://`） |
| `dependencies` | 否 | `dict[str, str]` | `4.30.4` | 声明依赖的其他 AstrBot 插件及 PEP 440 版本范围（键为 `author/name`，内部自动小写；提供方 `version` 须为合法 PEP 440 且默认不含预发布版） |

### `_conf_schema.json` 支持的字段类型（`DEFAULT_VALUE_MAP`）

| `type` | 默认值 | 引入版本 | 说明 |
| --- | --- | --- | --- |
| `int` | `0` | `3.4.15` | 整数输入（支持 `slider` 滑块） |
| `float` | `0.0` | `3.4.15` | 浮点数输入（支持 `slider` 滑块） |
| `bool` | `False` | `3.4.15` | 布尔开关 |
| `string` | `''` | `3.4.15` | 单行字符串（支持 `options` 下拉、`secret` 掩码（`>=4.28.0`，亦支持 `list`）与 `_special` 选择器） |
| `text` | `''` | `3.4.15` | 多行文本（支持 `editor_mode` 代码编辑器） |
| `list` | `[]` | `3.4.15` | 字符串列表 / 多选（支持 `options` / `labels` / `subtitles`、`secret` 掩码与 `_special`） |
| `file` | `[]` | `4.13.0` | 文件上传配置项（运行时保存为相对 `StarTools.get_data_dir()` 的 POSIX 路径列表 `list[str]`，如 `files/<key>/<name>`，单文件上限 `500 MiB`） |
| `object` | `{}` | `3.4.15` | 嵌套配置分组（必须包含 `items` 字段，否则抛 `KeyError`；支持 `collapsed: true` 默认折叠自 `4.30.0`） |
| `template_list` | `[]` | `4.10.4` | 基于模板的动态结构化列表 |
| `dict` | `{}` | `4.26.8` | 自由键值映射字典（`4.26.8` 纳入 `DEFAULT_VALUE_MAP`，`4.28.0` 起保留用户动态新增键） |

### `_conf_schema.json` 常用增强能力

| 能力 | 引入版本 | 说明 |
| --- | --- | --- |
| `editor_mode` | `3.5.10` | 代码编辑器模式（`editor_mode` / `editor_language` / `editor_theme`） |
| `condition` | `4.0.0` | 按同级字段值控制配置项的条件显示（对象格式 `{field_key: expected_value}`；嵌套 `object` 或 `template_list` 内仅能引用当前层字段，不可跨层引用根字段） |
| `_special` | `4.0.0` | 内置资源选择器（`select_provider` / `select_providers` / `select_provider_stt` / `select_provider_tts`；`4.30.4` 起新增 `select_provider_embedding` / `select_provider_rerank` / `select_provider_decision`；另有 `select_persona` / `select_knowledgebase`（存的是知识库名称 `kb_name` 列表而非 `kb_id`）/ `sender_id` / `umo`） |
| `slider` | `4.9.2` | `int` / `float` 类型的滑块控件（`min` / `max` / `step`） |
| `secret` | `4.28.0` | 掩码密钥字段（密码输入效果与敏感值脱敏） |
| `subtitles` | `4.29.1` | `list` / `options` 选项的本地化副标题元数据 |
| `collapsed` | `4.30.0` | `object` 配置分组默认收起状态（`collapsed: true`） |

### 支持的 `support_platforms` 平台 ID（`ADAPTER_NAME_2_TYPE`）

| 平台 ID | `PlatformAdapterType` 枚举 | 平台说明 |
| --- | --- | --- |
| `aiocqhttp` | `PlatformAdapterType.AIOCQHTTP` | OneBot v11 (aiocqhttp) |
| `qq_official` | `PlatformAdapterType.QQOFFICIAL` | QQ 官方机器人 (WebSocket) |
| `qq_official_webhook` | `PlatformAdapterType.QQOFFICIAL_WEBHOOK` | QQ 官方机器人 (Webhook) |
| `telegram` | `PlatformAdapterType.TELEGRAM` | Telegram |
| `wecom` | `PlatformAdapterType.WECOM` | 企业微信 |
| `wecom_ai_bot` | `PlatformAdapterType.WECOM_AI_BOT` | 企业微信智能机器人 |
| `lark` | `PlatformAdapterType.LARK` | 飞书 / Lark |
| `dingtalk` | `PlatformAdapterType.DINGTALK` | 钉钉 |
| `discord` | `PlatformAdapterType.DISCORD` | Discord |
| `slack` | `PlatformAdapterType.SLACK` | Slack |
| `kook` | `PlatformAdapterType.KOOK` | KOOK |
| `vocechat` | `PlatformAdapterType.VOCECHAT` | VoceChat |
| `weixin_official_account` | `PlatformAdapterType.WEIXIN_OFFICIAL_ACCOUNT` | 微信公众号 |
| `satori` | `PlatformAdapterType.SATORI` | Satori |
| `misskey` | `PlatformAdapterType.MISSKEY` | Misskey |
| `line` | `PlatformAdapterType.LINE` | LINE |
| `matrix` | `PlatformAdapterType.MATRIX` | Matrix |
| `weixin_oc` | `PlatformAdapterType.WEIXIN_OC` | 微信开放能力 (weixin_oc) |
| `mattermost` | `PlatformAdapterType.MATTERMOST` | Mattermost |
| `webchat` | `PlatformAdapterType.WEBCHAT` | WebChat / ChatUI |
| — | `PlatformAdapterType.ALL` | 匹配全部平台适配器（仅用于过滤器，不可写入 `support_platforms`） |

## 五、事件装饰器、过滤器与钩子全表（`astrbot.api.event.filter`）

> 导入：`from astrbot.api.event import filter`。所有事件/指令装饰器的 `**kwargs` 均支持传入 `priority: int = 0`（数值越大越先执行）和 `desc: str`（覆写 handler 描述，默认取函数 docstring）。同一处理函数可叠加多个过滤器装饰器（按逻辑与匹配）。

### 5.1 指令、过滤器与交互装饰器（逐项展开）

| 装饰器 / 类型 | 完整签名或成员 | 引入版本 | 说明 |
| --- | --- | --- | --- |
| `@filter.command` | `command(command_name: str \| None=None, sub_command: str \| None=None, alias: set \| None=None, **kwargs)` | `3.4.0` | 注册标准指令（受 `wake_prefix` 制约；不支持在同一方法叠加两个 `@filter.command`，请用 `alias`）；自动按参数注解解析，`bool` 参数须给默认值（否则 `"false"` 会被解析为 `True`），未注解必填参数会抛 `TypeError`，默认 `= None` 会将纯数字串转为 `int` |
| `@filter.command_group` | `command_group(command_group_name: str \| None=None, sub_command: str \| None=None, alias: set \| None=None, **kwargs)` | `3.4.0` | 注册指令组，返回对象支持 `@group.command(...)`、`@group.group(...)`、`@group.custom_filter(...)`；`custom_filter` 须放在 `command_group`/`group.command` **上方**，`@filter.permission_type` 只能挂在子指令而非组函数上 |
| `@filter.regex` | `regex(regex: str \| re.Pattern, **kwargs)` | `3.4.0` | 正则匹配去除唤醒前缀后的消息纯文本（`re.search`，不注入捕获组，需在处理器内再次 `re.search`） |
| `@filter.event_message_type` | `event_message_type(event_message_type: EventMessageType, **kwargs)` | `3.4.0` | 按消息场景过滤（对应过滤器类 `EventMessageTypeFilter`） |
| `EventMessageType` | `GROUP_MESSAGE` / `PRIVATE_MESSAGE` / `OTHER_MESSAGE` / `ALL` | `3.4.0` | 消息场景位标志枚举，支持按位或组合（如 `GROUP_MESSAGE \| PRIVATE_MESSAGE`） |
| `@filter.platform_adapter_type` | `platform_adapter_type(platform_adapter_type: PlatformAdapterType \| str, **kwargs)` | `3.4.0` | 仅匹配第四节列出的 20 个内置枚举平台适配器（自定义第三方适配器恒不匹配，请改在处理器或 `CustomFilter` 内判断 `event.get_platform_name()`） |
| `@filter.permission_type` | `permission_type(permission_type: PermissionType, raise_error: bool=True, **kwargs)` | `3.4.0` | 限制调用权限（`raise_error=True` 时回复无权限提示，`False` 则静默跳过）；**切勿用 `\|` 组合多个枚举值**（底层用 `==` 比较，组合后反而放行所有人） |
| `PermissionType` | `ADMIN` / `MEMBER`（`3.4.0`）、`GROUP_ADMIN` / `SHARED_GROUP_ADMIN`（`>=4.28.1`） | `3.4.0` | 权限枚举：AstrBot 全局管理员 / 普通成员 / 群聊内要求为 AstrBot 全局管理员（私聊放行，非平台群管理）/ 共享会话群管 |
| `@filter.custom_filter` | `custom_filter(custom_type_filter: type[CustomFilter] \| CustomFilterAnd \| CustomFilterOr, *args, **kwargs)` | `3.4.28` | 绑定自定义过滤器（须传 `CustomFilter` 子类或 `&`/`\|` 组合；传单个普通实例抛 `TypeError`，串联 3 个及以上过滤器须传实例 `A() & B() & C()`；`raise_error` 不生效） |
| `CustomFilter` | `filter(self, event: AstrMessageEvent, cfg: AstrBotConfig) -> bool` | `3.4.28` | 自定义过滤器基类；支持 `&`（与）和 `\|`（或）组合 |
| `@filter.button_action` | `button_action(action_id: str \| None=None, **kwargs)` | `4.29.4` | 监听跨平台按钮 `Button` 点击交互（对应过滤器类 `ButtonActionFilter`；`action_id=None` 时匹配全部按钮动作；按钮事件不会触发其他消息处理器或默认 LLM） |
| `@filter.ui_action` | `ui_action(action_id: str \| None=None, **kwargs)` | `4.30.0` | 监听本插件交互视图 `views/` 发起的动作回调（须定义在插件主模块中；抛出的异常文本会自动脱敏） |
| `@filter.llm_tool` / `@astrbot.api.llm_tool` | `llm_tool(name: str \| None=None, **kwargs)` | `<=3.4.0` | 将异步方法注册为 LLM 函数调用工具；`Args:` 支持 `string`/`number`/`object`/`array`/`boolean` 及 Python 类型 `int`/`float`/`str`/`bool`/`dict`/`list`（**不支持 `integer` 关键字**，且不会生成 JSON Schema `required`，多次 `yield` 仅保留最后一项） |
| `@astrbot.api.agent` | `agent(name: str, instruction: str, tools: list[str \| FunctionTool] \| None=None, run_hooks=None)` | `4.0.0` | **暂不可用**：`v4.30.4` 运行时权限包装导致 Handoff 无法触发且卸载泄漏，请改用 `FunctionTool` + `context.tool_loop_agent()` 的 `agent-as-tool` 模式 |

> **提示**：指令参数类型 `GreedyStr`（需从 `from astrbot.core.star.filter.command import GreedyStr` 导入）必须作为最后一个参数且**不可设置默认值**（设默认值会静默失效）；匹配时会先将连续空白/换行折叠为单个空格，无后续参数时收到 `""`。

### 5.2 事件生命周期钩子全表（`EventType` 共 16 类）

> **注意**：除表格中明确标明「允许 `yield` 回复」的消息处理器与 `@filter.llm_tool` 外，其余事件钩子**函数体内严禁出现任何 `yield` 语句**（即使处于不可达分支也会使函数变为异步生成器并触发 `AssertionError`）。

| 装饰器 | 回调签名 | 允许 `yield` 回复 | 引入版本 | 触发时机与说明 |
| --- | --- | --- | --- | --- |
| `@filter.on_astrbot_loaded()` | `(self)` | 否（无 `event`，可用 `context.send_message()`） | `3.4.35` | 冷启动时在所有 Provider 与平台加载完成后触发（**热重载或运行时安装插件不会触发**） |
| `@filter.on_platform_loaded()` | `(self)` | 否（无 `event`，可用 `context.send_message()`） | `4.1.0` | **每个**平台适配器实例启动或重载时触发一次（可能触发多次，逻辑须幂等） |
| `@filter.command` / `command_group` / `regex` / `event_message_type` / `button_action` / `ui_action` | `(self, event: AstrMessageEvent, ...)` | 是 | `3.4.0` | 收到平台消息、按钮点击或视图交互事件时触发（`AdapterMessageEvent`） |
| `@filter.on_waiting_llm_request()` | `(self, event: AstrMessageEvent)` | 否（需用 `await event.send()`） | `4.11.0` | 确定调用 LLM 但尚未进入会话排队锁前触发；调用 `event.stop_event()` 可取消本次 LLM 请求 |
| `@filter.on_llm_request()` | `(self, event: AstrMessageEvent, req: ProviderRequest)` | 否（需用 `await event.send()`） | `<=3.4.0` | 发起 LLM 请求前触发，可修改 `req.system_prompt` / `contexts` / `extra_user_content_parts` / `func_tool`，调用 `event.stop_event()` 可取消请求 |
| `@filter.on_llm_response()` | `(self, event: AstrMessageEvent, resp: LLMResponse)` | 否（需用 `await event.send()`） | `3.4.17` | LLM 返回最终响应后、发送前触发（此时助手消息已写入对话上下文；流式模式下已在增量输出后触发），可修改 `resp.completion_text` / `result_chain` |
| `@filter.on_agent_begin()` | `(self, event: AstrMessageEvent, run_context: ContextWrapper[AstrAgentContext])` | 否（需用 `await event.send()`） | `4.23.2` | 内置 Agent 运行开始时触发（注意 `context.tool_loop_agent()` 不触发此钩子） |
| `@filter.on_agent_done()` | `(self, event: AstrMessageEvent, run_context: ContextWrapper[AstrAgentContext], response: LLMResponse \| None)` | 否（需用 `await event.send()`） | `4.23.2` | 内置 Agent 退出时触发（含完成、错误、取消、步数耗尽；`response` 可能为 `None`） |
| `@filter.on_decorating_result()` | `(self, event: AstrMessageEvent)` | 否（需用 `await event.send()`） | `<=3.4.0` | 发送消息结果前触发，用于装饰或改写 `event.get_result()`（须判空；不作用于 `event.send()`/`context.send_message()`；流式回复仅在结束时触发） |
| `@filter.llm_tool()` / `@astrbot.api.llm_tool()` | `(self, event: AstrMessageEvent, ...)` | 是（或返回 `str`） | `<=3.4.0` | LLM 调用插件注册的函数工具时执行 |
| `@filter.on_using_llm_tool()` | `(self, event: AstrMessageEvent, tool: FunctionTool, tool_args: dict \| None)` | 否（需用 `await event.send()`） | `4.12.2` | 即将调用 LLM 工具前触发，可做日志、埋点或原地修改 `tool_args`（**无法阻止工具执行**，忽略 `event.stop_event()` 与异常） |
| `@filter.on_llm_tool_respond()` | `(self, event: AstrMessageEvent, tool: FunctionTool, tool_args: dict \| None, tool_result: CallToolResult \| None)` | 否（需用 `await event.send()`） | `4.12.2` | LLM 工具执行返回后触发（`tool_result` 为 `mcp.types.CallToolResult \| None`，通过 `.content` / `.isError` 读取；进入前会先 `event.clear_result()`） |
| `@filter.after_message_sent()` | `(self, event: AstrMessageEvent)` | 否（需用 `await event.send()`） | `<=3.4.0` | 非流式被动回复发送到平台后触发（不触发于流式回复、直接 `event.send()`/`context.send_message()` 或空消息链；此时 `event.get_result()` 仍可读） |
| `@filter.on_plugin_error()` | `(self, event: AstrMessageEvent, plugin_name: str \| None, handler_name: str, error: Exception, traceback_text: str)` | 否（需用 `await event.send()`） | `4.17.5` | 仅在插件 `AdapterMessageEvent` 消息处理器抛异常时触发（不含钩子/工具/生命周期/后台任务）；调用 `event.stop_event()` 可屏蔽默认报错回显 |
| `@filter.on_plugin_loaded()` | `(self, metadata: StarMetadata)` | 否（无 `event`） | `4.18.2` | 任意插件加载时触发（含未启用插件，此时 `metadata.activated` 为 `False` 且 `star_cls` 为 `None`；冷启动仅能监听自身之后加载的插件） |
| `@filter.on_plugin_unloaded()` | `(self, metadata: StarMetadata)` | 否（无 `event`） | `4.18.2` | 任意已激活插件卸载、停用、重载或退出时触发 |

## 六、插件基类、上下文与事件核心 API

### `Star`

导入：`from astrbot.api.star import Star`

#### 公开属性

| 属性 | 类型 | 引入版本 | 说明 |
| --- | --- | --- | --- |
| `self.context` | `Context` | `<=3.4.0` | AstrBot 核心上下文对象 |
| `self.name` | `str` | `4.9.2` | 当前插件名称（`4.17.3` 起在 `__init__` 执行前即注入类属性，取自规范化 `plugin_id`） |
| `self.author` | `str` | `4.9.2` | 当前插件作者名（`4.17.3` 起在 `__init__` 执行前即注入） |
| `self.plugin_id` | `str` | `4.17.3` | 插件唯一标识 `author/name`（`__init__` 前即注入；`Star` 内置 KV 存储的实际隔离键） |
| `self.logger` | `logging.Logger` | `4.26.8` | 绑定当前插件的分插件日志器（推荐使用） |

#### 公开方法（含内置 KV 混入 `PluginKVStoreMixin`）

| 方法签名 | 引入版本 | 状态 | 说明 |
| --- | --- | --- | --- |
| `async initialize(self) -> None` | `<=3.5.0` | 推荐 | 插件激活时异步调用，用于初始化资源和启动后台任务（注意冷启动时早于 Provider 和平台初始化，访问模型/平台请配合 `@filter.on_astrbot_loaded()`） |
| `async terminate(self) -> None` | `3.4.35` | 推荐 | 插件停用、卸载或重载时异步调用，用于释放资源（**须直接定义在具体 `Star` 子类上，不可从基类/Mixin 继承，且不可与 `__del__` 共存**） |
| `async text_to_image(self, text: str, return_url: bool=True, template_name: str \| None=None, umo: str \| None=None) -> str` | `<=3.5.0` | 推荐 | 将文本渲染为图片（默认 `return_url=True`；网络渲染失败时会回退本地路径，推荐直接传给 `event.image_result()`；内置模板名 `"base"` / `"astrbot_powershell"` / `"astrbot_vitepress"`，不含 `.html`；`umo` 自 `4.29.0`） |
| `async html_render(self, tmpl: str, data: dict, return_url: bool=True, options: dict \| None=None, umo: str \| None=None) -> str` | `<=3.5.18` | 推荐 | 用 HTML + Jinja2 模板渲染图片（无本地回退；`options` 合并在默认 `{"full_page": True, "type": "jpeg", "quality": 40}` 上，传 `type="png"` 时须同时传 `"quality": None`；`clip` 须含 `x`/`y`/`width`/`height`；`umo` 自 `4.29.0`） |
| `async put_kv_data(self, key: str, value: SUPPORTED_VALUE_TYPES) -> None` | `4.9.2` | 推荐 | 写入插件隔离的 KV 数据（SQLite JSON 存储支持 `str`/`int`/`float`/`bool`/`list`/`dict`/`None`；**传 `bytes` 会抛 JSON 序列化 `TypeError`**，二进制请先 Base64 编码） |
| `async get_kv_data(self, key: str, default: _VT) -> _VT \| None` | `4.9.2` | 推荐 | 读取插件隔离的 KV 数据，不存在时返回 `default`（**`default` 为必填参数，省略会抛 `TypeError`**；显式写入 `None` 时返回 `None` 而非 `default`） |
| `async delete_kv_data(self, key: str) -> None` | `4.9.2` | 推荐 | 删除插件隔离的 KV 键（卸载插件时自动清理全部 KV 自 `4.26.2`） |
| `__del__(self) -> None` | `<=3.4.0` | 已废弃 → `terminate()` | 旧版析构清理钩子，已废弃 |

### `StarMetadata`

> 导入：`from astrbot.core.star import StarMetadata`（未从 `astrbot.api.star` 导出）。由 `context.get_registered_star()`、`context.get_all_stars()`、`@filter.on_plugin_loaded` / `on_plugin_unloaded` 返回。

| 属性 | 类型 | 说明 |
| --- | --- | --- |
| `name` / `author` / `desc` / `short_desc` / `version` / `repo` | `str` / `str \| None` | 来自 `metadata.yaml` 的基础元数据 |
| `display_name` / `logo_path` | `str \| None` | 展示名与插件 Logo 本地路径 |
| `support_platforms` / `astrbot_version` / `dependencies` | `list[str]` / `str \| None` / `dict[str, SpecifierSet]` | 声明的平台兼容列表、AstrBot 版本范围与插件版本化依赖（`dependencies` 自 `4.30.4`） |
| `views` / `contributors` / `links` / `i18n` / `services` | `list` / `dict` | 视图声明、贡献者、项目链接、国际化资源与声明的服务 ID 列表（`services` 自 `4.30.4`） |
| `plugin_id`（`@property`） | `str` | 插件唯一 ID（规范化 `author/name`） |
| `star_cls` / `star_cls_type` / `module` | `Star \| None` / `type` / `ModuleType \| None` | 已加载插件的实例、类对象与模块对象（`activated=False` 时 `star_cls` 为 `None`） |
| `config` | `AstrBotConfig \| None` | 插件配置对象（若定义了 `_conf_schema.json`） |
| `activated` / `initialized` / `reserved` | `bool` | 是否启用 / 是否已完成 `initialize()`（自 `4.30.4`） / 是否为内置保留插件 |
| `module_path` / `root_dir_name` / `star_handler_full_names` | `str` / `list[str]` | 模块路径、插件目录名与该插件注册的 handler 全名列表 |

### `Context`

导入：`from astrbot.api.star import Context`

#### 公开属性

| 属性 | 别名 | 引入版本 | 说明 |
| --- | --- | --- | --- |
| `context.conversations` | `conversation_manager` | `4.30.0` | 事件溯源对话管理器（`ConversationManager`，详见第十节） |
| `context.persona_manager` | — | `4.0.0` | 人格设定与文件夹管理器（`PersonaManager`，详见第十节） |
| `context.kb_manager` | — | `4.5.0` | 内置知识库与向量检索管理器（`KnowledgeBaseManager`，详见第十节） |
| `context.cron_manager` | — | `4.14.0` | 定时任务 / 未来任务调度器（`CronJobManager`，详见第十节） |
| `context.service` | — | `4.30.4` | 跨插件类型化服务注册表（`PluginServiceRegistry`，详见第十节） |
| `context.message_history_manager` | — | `4.0.0` | 平台消息历史管理器（`PlatformMessageHistoryManager`，群聊历史与 `insert_message_chain()` 自 `4.27.0`，`count()` 自 `4.29.0`，详见第十节） |
| `context.decision` | — | `4.29.4` | 结构化决策模型服务（`DecisionService`，详见第八节） |
| `context.agent` | — | `4.30.0` | 编程式 Agent 运行时服务（`AgentService`，详见第九节） |
| `context.html_renderer` | — | `4.29.0` | 底层 HTML / 文转图渲染器（`HtmlRenderer`，详见第十节） |
| `context.platform_manager` | — | `<=3.4.0` | 平台适配器管理器（`PlatformManager`，详见第十节） |
| `context.provider_manager` | — | `<=3.4.0` | 模型提供商管理器（`ProviderManager`，详见第十节） |
| `context.astrbot_config_mgr` | — | `4.0.0` | 会话多配置文件管理器（`AstrBotConfigManager`，详见第十节） |
| `context.registered_web_apis` | — | `3.5.12` | 通过 `register_web_api()` 已注册的插件自定义 Web 路由列表 |

#### 公开方法（全部 37 项）

| 方法签名 | 引入版本 | 状态 | 说明 |
| --- | --- | --- | --- |
| `async llm_generate(self, *, chat_provider_id: str, prompt: str \| None=None, image_urls: list[str] \| None=None, audio_urls: list[str] \| None=None, tools: ToolSet \| None=None, system_prompt: str \| None=None, contexts: list[Message] \| None=None, **kwargs: Any) -> LLMResponse` | `4.5.7` | 推荐 | 调用指定聊天模型生成单次回复（不自动执行工具循环；Provider 不存在抛 `ProviderNotFoundError`，位于 `astrbot.core.exceptions`） |
| `async tool_loop_agent(self, *, event: AstrMessageEvent, chat_provider_id: str, prompt: str \| None=None, image_urls: list[str] \| None=None, audio_urls: list[str] \| None=None, extra_user_content_parts: list[ContentPart] \| None=None, tools: ToolSet \| None=None, system_prompt: str \| None=None, contexts: Sequence[Message \| dict[str, Any]] \| None=None, max_steps: int=128, tool_call_timeout: int=120, **kwargs: Any) -> LLMResponse` | `4.5.7` | 推荐 | 运行多步工具调用 Agent 循环直到产出最终回复（注意不透传 `temperature`/`max_tokens`，且不触发 `@filter.on_llm_request` / `on_using_llm_tool` / `on_agent_*` 钩子） |
| `async get_current_chat_provider_id(self, umo: str) -> str` | `4.5.7` | 推荐 | 获取指定 UMO 当前使用的聊天模型 Provider ID（未配置或不可用抛 `ProviderNotFoundError`） |
| `get_registered_star(self, star_name: str) -> StarMetadata \| None` | `<=3.4.0` | 推荐 | 按插件名获取已加载插件的 `StarMetadata` |
| `get_all_stars(self) -> list[StarMetadata]` | `<=3.4.0` | 推荐 | 获取所有已加载插件的 `StarMetadata` 列表 |
| `async reload_star(self, star_name: str) -> tuple[bool, str \| None]` | `4.30.4` | 推荐 | 按 `metadata.yaml` 中的 `name`（非 `author/name`）加载或热重载插件，返回 `(成功与否, 失败原因)`；**严禁在 `initialize()` / `terminate()` 中 `await`（会因 `_pm_lock` 死锁）** |
| `get_llm_tool_manager(self) -> FunctionToolManager` | `<=3.4.0` | 推荐 | 获取 `FunctionToolManager`（工具集合与 MCP 管理器，详见第十节） |
| `async activate_llm_tool_async(self, name: str) -> bool` | `4.27.3` | 推荐 | 异步启用已注册的函数工具 |
| `async deactivate_llm_tool_async(self, name: str) -> bool` | `4.27.3` | 推荐 | 异步停用已注册的函数工具 |
| `get_provider_by_id(self, provider_id: str) -> Provider \| TTSProvider \| STTProvider \| EmbeddingProvider \| RerankProvider \| DecisionProvider \| None` | `<=3.4.0` | 推荐 | 按 Provider ID 获取 LLM / TTS / STT / Embedding / Rerank / Decision 实例 |
| `get_all_providers(self) -> list[Provider]` | `<=3.4.0` | 推荐 | 获取所有聊天模型 Provider 列表 |
| `get_all_tts_providers(self) -> list[TTSProvider]` | `<=3.5.0` | 推荐 | 获取所有 TTS Provider 列表 |
| `get_all_stt_providers(self) -> list[STTProvider]` | `<=3.5.0` | 推荐 | 获取所有 STT Provider 列表 |
| `get_all_embedding_providers(self) -> list[EmbeddingProvider]` | `3.5.23` | 推荐 | 获取所有 Embedding Provider 列表 |
| `get_all_rerank_providers(self) -> list[RerankProvider]` | `4.30.4` | 推荐 | 获取所有 Rerank Provider 列表 |
| `async get_using_provider_async(self, umo: str \| None=None, *, locale: str='zh-CN') -> Provider \| None` | `4.27.3` | 推荐 | 异步获取当前会话使用的聊天模型 Provider |
| `async get_using_tts_provider_async(self, umo: str \| None=None) -> TTSProvider \| None` | `4.27.3` | 推荐 | 异步获取当前会话使用的 TTS Provider（若 WebUI 未开启自动语音回复开关会返回 `None`，此时可回退 `get_all_tts_providers()`） |
| `async get_using_stt_provider_async(self, umo: str \| None=None) -> STTProvider \| None` | `4.27.3` | 推荐 | 异步获取当前会话使用的 STT Provider（若未开启语音转文本开关会返回 `None`，可回退 `get_all_stt_providers()`） |
| `get_config(self, umo: str \| None=None) -> AstrBotConfig` | `4.0.0` | 推荐 | 读取默认配置或指定 UMO 生效的会话配置（含会话覆盖；事件处理内返回只读快照，调用 `save_config()` 会抛 `ValueError`） |
| `async get_locale(self, umo: str \| None=None) -> str` | `4.30.0` | 推荐 | 异步获取指定 UMO 或当前消息的系统回复语言（`zh-CN` / `en-US`） |
| `async send_message(self, session: str \| MessageSession, message_chain: MessageChain) -> bool` | `<=3.4.1` | 推荐 | 按 UMO 或 `MessageSession` 主动发送消息；返回是否找到匹配运行中的平台适配器（跳过 `ResultDecorateStage`/`RespondStage`，不执行 `use_t2i` 与消息钩子） |
| `add_llm_tools(self, *tools: FunctionTool) -> None` | `4.5.1` | 推荐 | 注册面向对象定义的 `FunctionTool` 实例列表 |
| `register_web_api(self, route: str, view_handler: WebApiHandler, methods: list[str], desc: str) -> None` | `3.5.12` | 推荐 | 注册插件自定义 HTTP API 路由（配合 `astrbot.api.web`） |
| `get_event_queue(self) -> Queue` | `<=3.4.0` | 推荐 | 获取平台消息事件队列（通常供平台适配器推送事件） |
| `get_platform_inst(self, platform_id: str) -> Platform \| None` | `4.0.0` | 推荐 | 按唯一 `platform_id` 获取平台适配器实例 |
| `get_db(self) -> BaseDatabase` | `<=3.4.0` | 推荐 | 获取 AstrBot 核心数据库访问对象 |
| `register_provider(self, provider: Provider) -> None` | `<=3.4.0` | 推荐 | 动态注册一个聊天模型 Provider 实例 |
| `activate_llm_tool(self, name: str) -> bool` | `<=3.4.0` | 已废弃 → `activate_llm_tool_async` | 同步启用函数工具（已废弃） |
| `deactivate_llm_tool(self, name: str) -> bool` | `<=3.4.0` | 已废弃 → `deactivate_llm_tool_async` | 同步停用函数工具（已废弃） |
| `get_using_provider(self, umo: str \| None=None) -> Provider \| None` | `<=3.4.0` | 已废弃 → `get_using_provider_async` | 同步获取当前聊天模型 Provider（已废弃） |
| `get_using_tts_provider(self, umo: str \| None=None) -> TTSProvider \| None` | `<=3.5.0` | 已废弃 → `get_using_tts_provider_async` | 同步获取当前 TTS Provider（已废弃） |
| `get_using_stt_provider(self, umo: str \| None=None) -> STTProvider \| None` | `<=3.5.0` | 已废弃 → `get_using_stt_provider_async` | 同步获取当前 STT Provider（已废弃） |
| `get_platform(self, platform_type: PlatformAdapterType \| str) -> Platform \| None` | `3.4.35` | 已废弃 → `get_platform_inst` | 按平台类型获取适配器（`4.0.0` 起废弃） |
| `register_llm_tool(self, name: str, func_args: list, desc: str, func_obj) -> None` | `<=3.4.0` | 已废弃 → `@filter.llm_tool()` | 函数式注册 LLM 工具（已废弃） |
| `unregister_llm_tool(self, name: str) -> None` | `<=3.4.0` | 已废弃 → `deactivate_llm_tool_async` | 注销 LLM 工具（已废弃） |
| `register_commands(self, star_name, command_name, desc, priority, awaitable, use_regex=False, ignore_prefix=False) -> None` | `<=3.4.0` | 已废弃 → `@filter.command()` | 函数式注册指令（`3.4.0` 起废弃） |
| `register_task(self, task: Awaitable, desc: str) -> None` | `<=3.4.0` | 已废弃 → `asyncio.create_task()` | 注册后台任务（已废弃） |

### `StarTools`

导入：`from astrbot.api.star import StarTools`

| 方法签名 | 引入版本 | 状态 | 说明 |
| --- | --- | --- | --- |
| `@classmethod get_data_dir(cls, plugin_name: str \| None=None) -> Path` | `3.5.3` | 推荐 | 自动创建并返回插件专属数据目录 `data/plugin_data/{plugin_name}`（省略 `plugin_name` 仅支持在插件主模块内调用，子模块或导入阶段须显式传插件名；使用原始 `metadata.name` 大小写） |
| `@classmethod async send_message(cls, session: str \| MessageSession, message_chain: MessageChain) -> bool` | `3.5.3` | 推荐 | 便捷类方法：按 UMO 主动发送消息（返回是否命中运行中平台，不走回复装饰管线） |
| `@classmethod async create_message(cls, type: str, self_id: str, session_id: str, sender: MessageMember, message: list[BaseMessageComponent], message_str: str, message_id: str='', raw_message: object=None, group_id: str='') -> AstrBotMessage` | `3.5.3` | 推荐 | 构造 `AstrBotMessage` 对象（`type` 仅接受 `"GroupMessage"` / `"FriendMessage"` / `"OtherMessage"`，群消息须同时填 `group_id`） |
| `@classmethod async create_event(cls, abm: AstrBotMessage, platform: str='aiocqhttp', is_wake: bool=True) -> None` | `3.5.3` | 推荐 | 按平台实例 ID（优先）或适配器类型名投递合成事件到消息管线（**默认 `is_wake=True` 会跳过唤醒检测导致 `@filter.command` 与默认 LLM 不触发，需触发指令/LLM 时请传 `is_wake=False`**） |
| `@classmethod async activate_llm_tool_async(cls, name: str) -> bool` | `4.27.3` | 推荐 | 异步启用函数工具 |
| `@classmethod async deactivate_llm_tool_async(cls, name: str) -> bool` | `4.27.3` | 推荐 | 异步停用函数工具 |
| `@classmethod activate_llm_tool(cls, name: str) -> bool` | `3.5.3` | 已废弃 → `activate_llm_tool_async` | 同步启用函数工具（已废弃） |
| `@classmethod deactivate_llm_tool(cls, name: str) -> bool` | `3.5.3` | 已废弃 → `deactivate_llm_tool_async` | 同步停用函数工具（已废弃） |
| `@classmethod register_llm_tool(cls, name, func_args, desc, func_obj) -> None` | `3.5.3` | 已废弃 → `@filter.llm_tool()` | 委托给已废弃的 `context.register_llm_tool` |
| `@classmethod unregister_llm_tool(cls, name: str) -> None` | `3.5.3` | 已废弃 → `deactivate_llm_tool_async` | 委托给已废弃的 `context.unregister_llm_tool` |

### `AstrBotConfig`

导入：`from astrbot.api import AstrBotConfig`（通常通过插件 `__init__(self, context: Context, config: AstrBotConfig)` 自动注入，或由 `context.get_config(umo)` 返回；本身继承 `dict`）

| 成员签名 | 引入版本 | 说明 |
| --- | --- | --- |
| `config[key]` / `config.get(key, default)` | `3.4.15` | 像普通字典一样读写配置项 |
| `save_config(self, replace_config: dict \| None=None, *, indent: int=2) -> None` | `3.4.15` | 将当前配置同步写回 JSON 文件（传 `replace_config` 时执行 `dict.update()` 合并而非整份覆盖；将键设为 `None` 下次加载会被重置为 schema 默认值） |
| `async save_config_async(self, replace_config: dict \| None=None, *, indent: int=2) -> bool` | `4.26.7` | 在异步上下文中非阻塞地保存配置文件（同样执行合并写入；在只读配置快照上调用会抛 `ValueError`） |
| `check_exist(self) -> bool` | `3.4.15` | 检查配置文件是否已落盘存在 |
| `check_config_integrity(self, refer_conf: dict, conf: dict, path='', schema: dict \| None=None)` | `3.4.15` | 按默认配置与 schema 补齐缺失键并校验完整性 |
| `schema` / `config_path` / `default_config`（属性） | `3.4.15` | 当前配置的 schema 定义、磁盘文件路径与默认配置字典 |

### `AstrMessageEvent`

导入：`from astrbot.api.event import AstrMessageEvent`

#### 常用公开属性

| 属性 | 类型 | 说明 |
| --- | --- | --- |
| `message_obj` | `AstrBotMessage` | 原始平台消息封装对象（含 `raw_message`、`message_id`、`timestamp`、`sender`、`group` 等） |
| `message_str` | `str` | 消息纯文本内容（等价于 `event.get_message_str()`） |
| `platform_meta` | `PlatformMetadata` | 当前平台适配器元数据（含 `id`、`name` 等） |
| `session` | `MessageSession` | 结构化会话标识对象 |
| `created_at` | `float` | 事件创建时间戳（秒） |
| `is_at_or_wake_command` | `bool` | 是否通过 `@机器人` 或唤醒前缀触发 |
| `role` | `str` | 发送者权限角色（`"admin"` 或 `"member"`） |
| `plugins_name` | `list[str] \| None` | 指定本次事件仅激活的插件白名单（`None` 表示不限制） |

#### 公开方法

| 方法签名 | 引入版本 | 状态 | 说明 |
| --- | --- | --- | --- |
| `@property unified_msg_origin -> str` | `<=3.4.0` | 推荐 | 统一消息来源标识（UMO）；注意开启 `unique_session` 时群 UMO 会包含用户 ID |
| `@property session_id -> str` | `<=3.4.0` | 推荐 | 当前会话 ID（开启隔离对话后可能被改写，按群定位请用 `get_group_id()`） |
| `get_platform_name(self) -> str` | `<=3.4.0` | 推荐 | 获取平台适配器类型名（如 `aiocqhttp` / `telegram`） |
| `get_platform_id(self) -> str` | `4.0.0` | 推荐 | 获取平台适配器实例唯一 ID（配合 `context.get_platform_inst()`） |
| `get_message_str(self) -> str` | `<=3.4.0` | 推荐 | 获取纯文本消息内容 |
| `get_message_outline(self) -> str` | `<=3.4.0` | 推荐 | 获取带媒体占位符（如 `[图片]`）的消息概要 |
| `get_messages(self) -> list[BaseMessageComponent]` | `<=3.4.0` | 推荐 | 获取完整消息组件链 `list[BaseMessageComponent]` |
| `is_button_interaction(self) -> bool` | `4.29.4` | 推荐 | 判断是否为跨平台按钮点击交互事件 |
| `get_button_interaction(self) -> ButtonInteraction \| None` | `4.29.4` | 推荐 | 获取按钮点击交互载荷 `ButtonInteraction` |
| `get_ui_interaction(self) -> UIInteraction \| None` | `4.30.0` | 推荐 | 获取交互视图回调载荷 `UIInteraction` |
| `view_result(self, *, data: dict, name: str \| None=None, text: str='', title: str='') -> ViewResult` | `4.30.0` | 推荐 | 创建命名交互视图（填 `name`）或原地更新当前视图快照（省略 `name`） |
| `get_message_type(self) -> MessageType` | `<=3.4.0` | 推荐 | 获取 `MessageType`（`GROUP_MESSAGE` / `FRIEND_MESSAGE` / `OTHER_MESSAGE`） |
| `get_session_id(self) -> str` | `<=3.4.0` | 推荐 | 获取会话 ID |
| `get_group_id(self) -> str` | `<=3.4.0` | 推荐 | 获取原始群组 ID（私聊为空字符串；按群存数据务必用此方法） |
| `get_self_id(self) -> str` | `<=3.4.0` | 推荐 | 获取机器人自身 ID |
| `get_sender_id(self) -> str` | `<=3.4.0` | 推荐 | 获取消息发送者 ID |
| `get_sender_name(self) -> str` | `<=3.4.0` | 推荐 | 获取消息发送者昵称 |
| `set_extra(self, key, value) -> None` | `<=3.4.0` | 推荐 | 在事件生命周期内附加自定义键值（建议加插件前缀如 `my_plugin:key` 以避免与框架内部保留键冲突） |
| `get_extra(self, key: str \| None=None, default=None) -> Any` | `<=3.4.0` | 推荐 | 读取事件附加键值（`key=None` 返回内部可变字典本身而非副本） |
| `clear_extra(self) -> None` | `<=3.4.0` | 谨慎使用 | 清空整个 `extra` 字典（会一并清除框架管线保留状态，常规插件请勿调用） |
| `track_temporary_local_file(self, path: str) -> None` | `4.22.0` | 推荐 | 登记事件结束后由框架 `finally` 块自动删除的本地临时文件（仅限文件，不删目录） |
| `untrack_temporary_local_file(self, path: str) -> None` | `4.28.1` | 推荐 | 取消自动清理登记（将入站媒体路径交给后台 `create_task` 时必须先调用，否则事件结束即删除文件） |
| `is_private_chat(self) -> bool` | `<=3.4.0` | 推荐 | 是否为私聊消息 |
| `is_wake_up(self) -> bool` | `<=3.4.0` | 推荐 | 是否已通过唤醒阶段 |
| `is_admin(self) -> bool` | `<=3.4.0` | 推荐 | 发送者是否为 AstrBot 管理员 |
| `async send(self, message: MessageChain) -> None` | `<=3.4.0` | 推荐 | 直接向当前会话发送 `MessageChain`（不可传裸 `str`；会自动设置 `_has_send_oper` 抑制默认 LLM，但不走 `on_decorating_result` / `use_t2i`） |
| `async send_streaming(self, generator: AsyncGenerator[MessageChain, None], use_fallback: bool=False) -> None` | `3.5.3` | 推荐 | 发送异步流式消息（生成器每次需 `yield` 增量 `MessageChain`，可用 `MessageChain(type="break")` 强制分段；非流式平台上 `use_fallback=False` 会整段缓冲后单条发出，`use_fallback=True` 则按句号等标点实时分段发送；基类默认为空操作） |
| `async send_typing(self) -> None` | `4.16.0` | 推荐 | 发送「正在输入」状态（内置仅 `telegram` / `webchat` / `weixin_oc` 实现，其余平台静默跳过） |
| `async stop_typing(self) -> None` | `4.22.2` | 推荐 | 停止「正在输入」状态（内置仅 `weixin_oc` 实现，其余平台静默跳过） |
| `async react(self, emoji: str) -> None` | `4.3.0` | 推荐 | 对当前消息添加表情回应（仅 `discord` / `telegram` / `lark` 原生支持，其中 **`lark` 须传飞书 `emoji_type` 名称如 `"THUMBSUP"` 而非 Unicode**；其余 17 个平台会降级为发送一条普通聊天消息并抑制默认 LLM） |
| `async get_group(self, group_id: str \| None=None, **kwargs) -> Group \| None` | `<=3.4.0` | 推荐 | 异步获取群信息 `Group`（私聊返回 `None`；除 `group_id` 外其余字段均可为 `None`，部分平台不填充 `members`） |
| `set_result(self, result: MessageEventResult \| str) -> None` | `<=3.4.0` | 推荐 | 设置事件待发送结果 `MessageEventResult`（不可传 `ViewResult`） |
| `get_result(self) -> MessageEventResult \| None` | `<=3.4.0` | 推荐 | 获取当前事件结果 `MessageEventResult` |
| `clear_result(self) -> None` | `<=3.4.0` | 推荐 | 清除当前事件结果 |
| `stop_event(self) -> None` | `<=3.4.0` | 推荐 | 终止事件向后续插件与默认 LLM 传播（**务必先 `yield` 回复再调用 `stop_event()`**，若在 `yield` 前调用会导致回复被管线丢弃） |
| `continue_event(self) -> None` | `<=3.4.0` | 推荐 | 恢复事件继续传播 |
| `is_stopped(self) -> bool` | `<=3.4.0` | 推荐 | 查询事件是否已被终止传播 |
| `should_call_llm(self, call_llm: bool) -> None` | `3.4.31` | 推荐 | **注意布尔语义反转**：传 `True` 表示**禁止**触发默认 LLM 请求链路，传 `False`（默认）表示允许继续触发默认 LLM；任何 `yield` 或 `event.send()` 也会自动抑制默认 LLM |
| `make_result(self) -> MessageEventResult` | `<=3.4.0` | 推荐 | 创建空的 `MessageEventResult` 以便链式构建回复 |
| `plain_result(self, text: str) -> MessageEventResult` | `<=3.4.0` | 推荐 | 创建单条纯文本回复结果 |
| `image_result(self, url_or_path: str) -> MessageEventResult` | `<=3.4.0` | 推荐 | 创建单条图片回复结果（须传 `str`，不可传 `Path`、`file://` 或 `base64://`；自动识别 `http` URL 与本地路径） |
| `chain_result(self, chain: list[BaseMessageComponent]) -> MessageEventResult` | `<=3.4.0` | 推荐 | 用组件列表创建回复结果 |
| `request_llm(...) -> ProviderRequest` | `<=3.4.0` | 已废弃 → `llm_generate` / `agent.run_turn` | 旧式事件内构造 `ProviderRequest`（`4.14.1` 起标明过时） |

> 注：`AstrMessageEvent` 上另有框架内部辅助方法 `cleanup_temporary_local_files()`（由管线收尾调用）与 `process_buffer()`（流式分段解析），插件业务代码无需手动调用。

### `MessageChain`、`MessageEventResult` 与结果枚举

导入：`from astrbot.api.event import MessageChain, MessageEventResult, EventResultType, ResultContentType`

#### `MessageChain` 方法

| 方法签名 | 引入版本 | 状态 | 说明 |
| --- | --- | --- | --- |
| `derive(self, chain: list[BaseMessageComponent] \| None=None) -> MessageChain` | `4.24.2` | 推荐 | 派生新 `MessageChain`（即使对 `MessageEventResult` 调用也返回普通 `MessageChain`，且 `chain=None` 产生空链而非浅拷贝） |
| `message(self, message: str) -> MessageChain` | `<=3.4.0` | 推荐 | 追加 `Plain` 文本组件 |
| `at(self, name: str, qq: str \| int) -> MessageChain` | `3.5.1` | 推荐 | 追加 `At` 提及组件 |
| `at_all(self) -> MessageChain` | `3.5.1` | 推荐 | 追加 `AtAll` 提及全体组件 |
| `url_image(self, url: str) -> MessageChain` | `<=3.4.0` | 推荐 | 追加网络图片组件 |
| `file_image(self, path: str) -> MessageChain` | `<=3.4.0` | 推荐 | 追加本地图片组件 |
| `base64_image(self, base64_str: str) -> MessageChain` | `<=3.5.0` | 推荐 | 追加 Base64 图片组件（须传纯 Base64 字符串，**不要带** `base64://` 或 `data:image/...;base64,` 前缀） |
| `use_t2i(self, use_t2i: bool) -> MessageChain` | `<=3.4.0` | 推荐 | 开关文本转图片渲染（仅对 `yield` 被动回复且纯文本长度超过阈值生效；`event.send()` 与 `context.send_message()` 会忽略此标记） |
| `use_markdown(self, use: bool \| None=True) -> MessageChain` | `4.24.2` | 推荐 | 控制是否使用 Markdown 发送（如 QQ 官方主动消息强制纯文本） |
| `get_plain_text(self, with_other_comps_mark: bool=False) -> str` | `<=3.4.0` | 推荐 | 提取消息链中的纯文本内容（各 `Plain` 段以单个空格 `" "` 拼接） |
| `squash_plain(self) -> MessageChain \| None` | `3.5.3` | 推荐 | 原地合并消息链中所有 `Plain` 段到首个 `Plain`（跨越非文本段拼接，链为空时返回 `None`） |
| `error(self, message: str)` | `<=3.4.0` | 已废弃 → `message()` | 追加错误文本（已废弃） |

> **提示**：消息处理器中**不要直接 `yield MessageChain(...)`**（管线只发送 `MessageEventResult`，直接 `yield MessageChain` 会被静默丢弃），请用 `yield event.make_result()...` 或 `yield event.chain_result([...])`。

#### `MessageEventResult` 方法与枚举（继承自 `MessageChain`）

| 符号 / 方法签名 | 引入版本 | 说明 |
| --- | --- | --- |
| `stop_event(self) -> MessageEventResult` | `<=3.4.0` | 标记结果为 `EventResultType.STOP`（**切勿 `yield event.plain_result("...").stop_event()`**，否则该回复会被管线丢弃；请先 `yield` 再调用 `event.stop_event()`） |
| `continue_event(self) -> MessageEventResult` | `<=3.4.0` | 标记结果为 `EventResultType.CONTINUE` |
| `is_stopped(self) -> bool` | `<=3.4.0` | 检查结果是否为 `STOP` |
| `set_async_stream(self, stream: AsyncGenerator) -> MessageEventResult` | `3.5.3` | 挂载流式异步生成器（**必须同时链式调用 `.set_result_content_type(ResultContentType.STREAMING_RESULT)` 才会生效**） |
| `set_result_content_type(self, typ: ResultContentType) -> MessageEventResult` | `<=3.5.0` | 设置结果内容类型（属性 `result_content_type`） |
| `is_llm_result(self) -> bool` | `<=3.5.0` | 是否为 LLM 生成结果 |
| `is_model_result(self) -> bool` | `4.19.2` | 是否为模型执行结果（含第三方 Agent Runner 错误） |
| `EventResultType` | `<=3.4.0` | 事件传播控制枚举：`CONTINUE` / `STOP` |
| `ResultContentType` | `<=3.5.0` | 结果内容分类枚举：`LLM_RESULT` / `AGENT_RUNNER_ERROR` / `GENERAL_RESULT` / `STREAMING_RESULT` / `STREAMING_FINISH` |

## 七、消息组件与交互式视图（`astrbot.api.message_components` & `astrbot.api.interactive_ui`）

### 7.1 全部消息组件（`astrbot.api.message_components` 共 30 个类）

导入：`import astrbot.api.message_components as Comp`

#### 基础、媒体与交互组件

| 组件类 | 核心字段 | 常用方法 | 引入版本 | 说明 |
| --- | --- | --- | --- | --- |
| `ComponentType` | 枚举全部组件类型名 | — | `<=3.4.0` | 消息段 `type` 标识符枚举 |
| `BaseMessageComponent` | `type` | `toDict()` / `async to_dict()` | `<=3.4.0` | 所有消息组件的抽象基类 |
| `Plain` | `text: str` | `toDict()` / `async to_dict()` | `<=3.4.0` | 纯文本消息段 |
| `Image` | `file`, `url`, `path` | `fromURL(url)` / `fromFileSystem(path)` / `fromBase64(b64)` / `fromBytes(b)` / `fromIO(io)` / `async convert_to_file_path()` / `async convert_to_base64()` / `async register_to_file_service()` | `<=3.4.0` | 图片消息段（`fromBase64` 传纯 Base64；`register_to_file_service()` 需配置 `callback_api_base`） |
| `Record` | `file`, `url`, `text`, `path` | `fromFileSystem(path)` / `fromURL(url)` / `fromBase64(b64)` / `async convert_to_file_path()` / `async convert_to_base64()` / `async register_to_file_service()` | `<=3.4.0` | 语音消息段（无 `fromBytes`/`fromIO`；发送时由 `RespondStage` 独立拆条发送） |
| `Video` | `file`, `url`, `cover`, `path` | `fromFileSystem(path)` / `fromURL(url)` / `fromBase64(b64)` / `async convert_to_file_path()` / `async register_to_file_service()` | `<=3.4.0` | 视频消息段（无 `fromBytes`/`fromIO`/`convert_to_base64()`） |
| `File` | `name`（必填）, `file_`, `url` | `async get_file(allow_return_url=False)` / `async register_to_file_service()` | `<=3.5.0` | 文件消息段（无 `from*` 工厂方法；远程文件须传 `url=` 而非 `file=`；异步处理器中请 `await get_file()`，同步 `.file` 属性会返回 `""`） |
| `Button` | `id`, `label`, `action`, `style`（`Button.Style`: `DEFAULT`/`PRIMARY`/`SUCCESS`/`DANGER`） | `toDict()` | `4.29.4` | 跨平台交互按钮（仅关键字构造；`CallbackAction.data` 须为严格 JSON，不允许 `NaN`/`Inf`） |
| `ActionRow` | `buttons`, `fallback_text`, `action_timeout` | `action_expires_at` / `toDict()` | `4.29.4` | 一行跨平台按钮容器（仅关键字构造；**被动 `yield` 时必须搭配非空 `Plain` 等组件，单独 `yield` 会被 `RespondStage` 当空消息丢弃**） |
| `ButtonInteraction` | `action_id`, `data`, `interaction_id`, `source_message_id`, `callback_data` | — | `4.29.4` | 按钮点击入站交互载荷（由 `event.get_button_interaction()` 获取） |
| `InteractiveView` | `view_id`, `module`, `name`, `version`, `fallback_text`, `title` | — | `4.30.0` | 出站交互式视图卡片引用（通常由 `event.view_result()` 自动构造） |
| `ViewContext` | `id`, `name`, `version`, `revision`, `data` | — | `4.30.0` | 触发动作时的持久化视图快照上下文（挂载在 `UIInteraction.view`） |
| `UIInteraction` | `action_id`, `interaction_id`, `data`, `source`, `source_message_id`, `view` | — | `4.30.0` | 插件交互视图入站动作载荷（由 `event.get_ui_interaction()` 获取） |

#### 提及、引用、转发与平台扩展段

> **提示**：以下除 `Node` / `Nodes` / `Dice` / `RPS` / `Shake` / `Json` 外，均仅接受关键字参数构造；仅含 `At` / `AtAll` / `Reply` 的消息链会被 `RespondStage` 视为空消息丢弃，被动 `yield` 时须搭配非空 `Plain` 或媒体段。

| 组件类 | 核心字段 | 说明 |
| --- | --- | --- |
| `At` | `qq`（必填）, `name` | 提及（`@`）指定用户 |
| `AtAll` | `qq`（默认 `"all"`） | 提及全体成员（`@全体成员`，须搭配 `Plain` 等内容） |
| `Reply` | `id`（必填）, `chain`, `sender_id`, `sender_nickname`, `time`, `message_str`, `text`, `qq`, `seq` | 引用 / 回复指定消息 ID（须搭配 `Plain` 等内容） |
| `Face` | `id`（必填） | 平台内置表情 ID（如 QQ 经典表情） |
| `Poke` | `id`（必填有效目标 ID）, `qq`, `_type`（实例化后赋值） | 戳一戳消息段（`_type` 默认 `"126"`，因 Pydantic 私有属性机制不可在 `__init__` 中传入） |
| `Forward` | `id`（必填） | 合并转发消息引用 ID |
| `Node` | `id`, `name`, `uin`, `content`, `seq`, `time` | 合并转发中的单条消息节点 |
| `Nodes` | `nodes: list[Node]` | 多条 `Node` 组成的合并转发消息集合 |
| `Music` | `_type`（实例化后赋值 `"qq"`/`"163"`/`"xm"`/`"custom"`）, `id`, `url`, `audio`, `title`, `content`, `image` | 音乐分享卡片消息段（`custom` 时必填 `url`/`audio`/`title`；`_type` 须在构造后赋值 `music._type = ...`） |
| `Share` | `url`（必填）, `title`（必填）, `content`, `image` | 链接分享卡片消息段 |
| `Location` | `lat`（必填）, `lon`（必填）, `title`, `content` | 地理位置消息段 |
| `Contact` | `_type`（实例化后赋值 `"qq"`/`"group"`）, `id`（必填） | 好友 / 群名片推荐消息段（`_type` 须在构造后赋值 `contact._type = ...`） |
| `Dice` | `type` | 掷骰子魔法表情（平台相关，如 OneBot） |
| `RPS` | `type` | 猜拳魔法表情（平台相关，如 OneBot） |
| `Shake` | `type` | 窗口抖动消息段（平台相关） |
| `Json` | `data`（非空 `dict` 或合法 JSON `str`） | 平台原生 JSON 卡片消息段 |
| `Unknown` | `text`（必填） | 无法识别的未知消息段兜底表示 |

### 7.2 交互式视图模型（`astrbot.api.interactive_ui`）

导入：`from astrbot.api.interactive_ui import ViewSpec, ViewResult`（引入版本：`4.30.0`）

| 类 / 成员 | 字段与方法 | 说明 |
| --- | --- | --- |
| `ViewSpec` | `name: str`（正则 `^[a-zA-Z0-9_-]+$`）、`target: Literal['chat_message', 'chat_workbench', 'chat_workbench_with_launcher', 'plugin_page']`、`title: str`、`description: str`、`icon: str \| None`（`>=4.30.4`）、`version: int = 1`、`actions: list[str]`；属性 `entry -> Path` | 声明插件可视化视图规格（禁用未知额外字段；`plugin_page` 禁止声明 `actions`，须改用插件 Web API；`icon` **仅对 `plugin_page` 生效，路径相对于插件根目录**且仅支持 `.png`/`.webp`/`.svg`；`entry` 返回 `views/{name}/index.html`） |
| `ViewResult` | `name: str \| None`、`data: dict[str, Any]`、`text: str = ''`、`title: str = ''` | 由 `event.view_result(...)` 构造返回（须在插件主模块中调用且仅通过 `yield`/`return` 返回，不可传给 `event.send()`/`set_result()`）；提供 `name` 时新建命名视图卡片，省略 `name` 时原地更新快照（更新模式禁止传非空 `text` 或 `title`，且 `@filter.llm_tool` 不可返回无 `name` 的更新视图） |

## 八、模型 Provider 与决策服务（`astrbot.api.provider` & `context.decision`）

导入：`from astrbot.api.provider import ...`

### 8.1 模型 Provider 基类与注册机制

| 类 / 装饰器 | 核心方法或字段 | 引入版本 | 说明 |
| --- | --- | --- | --- |
| `AbstractProvider` | `set_model(model_name)`、`get_model() -> str`、`meta() -> ProviderMeta`、`async test() -> None` | `<=3.4.0` | 所有 Provider 的公共抽象基类（定义于 `astrbot.core.provider.provider`，未由 `astrbot.api.provider` 导出） |
| `Provider` | `async text_chat(...) -> LLMResponse`、`async text_chat_stream(...) -> AsyncGenerator[LLMResponse, None]`、`async get_models() -> list[str]`、`get_current_key() -> str`、`get_keys() -> list[str]`、`set_key(key: str)`、`async pop_record(context)` | `<=3.4.0` | 聊天大模型 Provider（工具参数名为 `func_tool=`；`text_chat_stream` 先产出 `is_chunk=True` 增量再产出 1 条 `is_chunk=False` 完整汇总，需在循环内即时读取 `completion_text`；常规插件优先用 `context.llm_generate()` / `tool_loop_agent()`） |
| `TTSProvider` | `async get_audio(text: str) -> str`、`support_stream() -> bool`、`async get_audio_stream(text_queue, audio_queue) -> None`、`async test()` | `<=3.5.0` | 语音合成 Provider（`get_audio` 返回本地音频路径；流式 `get_audio_stream` 向 `text_queue` 放入 `None` 结束，从 `audio_queue` 读取 `bytes` 或 `(type, bytes)` 至 `None`） |
| `STTProvider` | `async get_text(audio_url: str) -> str`、`async test()` | `<=3.5.0` | 语音转文本 Provider（输入本地路径或音频 URL，返回识别文本） |
| `EmbeddingProvider` | `async get_embedding(text: str) -> list[float]`、`async get_embeddings(text: list[str]) -> list[list[float]]`、`async get_embeddings_batch(texts, batch_size=16, tasks_limit=3, max_retries=3, progress_callback=None)`、`get_dim() -> int`、`async test()` | `3.5.12` | 向量嵌入 Provider（`progress_callback` 须为 `async def cb(done, total)`；通过 `get_all_embedding_providers()` 或 `get_provider_by_id()` 获取实例） |
| `RerankProvider` | `async rerank(query: str, documents: list[str], top_n: int \| None=None) -> list[RerankResult]`、`async test()` | `4.0.0` | 文本重排 Provider（通过 `context.get_all_rerank_providers()`（`>=4.30.4`）或 `context.get_provider_by_id()` 获取；`RerankResult` 位于 `astrbot.core.provider.entities`，含 `index` 与 `relevance_score`） |
| `DecisionProvider` | `async ask(questions: Mapping[str, DecisionQuestion], state: DecisionState \| None=None, *, request_max_retries: int=0) -> Mapping[str, DecisionAnswer]`、`async test()` | `4.29.4` | 低延迟结构化决策 Provider（常规插件应通过 `context.decision` 调用） |
| `ProviderType` | `CHAT_COMPLETION` / `SPEECH_TO_TEXT` / `TEXT_TO_SPEECH` / `EMBEDDING` / `RERANK` / `DECISION` | `<=3.5.0` | 模型提供商类型枚举 |
| `ProviderMetaData` | `desc`, `cls_type`, `default_config_tmpl`, `provider_display_name` | `<=3.4.0` | 提供商适配器注册元数据 |
| `@register_provider_adapter` | `register_provider_adapter(provider_type_name, desc, provider_type=ProviderType.CHAT_COMPLETION, default_config_tmpl=None, provider_display_name=None)` | `<=3.5.0` | 自定义模型提供商注册装饰器（位于 `astrbot.core.provider.register`；`default_config_tmpl` 必须含 `"provider_type": ProviderType.xxx.value`，否则 WebUI 不显示；构造函数签名为 `(provider_config, provider_settings)`） |

> 注：`astrbot.api.provider` 亦重导出 `Conversation` 与 `Personality` 数据模型以保持历史兼容。

### 8.2 请求与响应数据模型（`ProviderRequest` & `LLMResponse`）

| 模型类 | 核心字段与方法 | 说明 |
| --- | --- | --- |
| `ProviderRequest` | `prompt`, `session_id`, `image_urls`, `audio_urls`, `extra_user_content_parts`（`>=4.10.3`）, `func_tool`, `contexts`, `system_prompt`, `conversation`, `tool_calls_result`, `model`；方法 `append_tool_calls_result()`、`async assemble_context()` | 传给 `@filter.on_llm_request` 钩子的可修改请求对象 |
| `LLMResponse` | `role`, `completion_text`（可读写属性）, `result_chain: MessageChain \| None`, `tools_call_name`, `tools_call_args`, `tools_call_ids`, `tools_call_extra_content`, `reasoning_content`, `reasoning_signature`, `raw_completion`, `is_chunk`, `id`, `usage`, `context_token_usage` | `llm_generate()` / `tool_loop_agent()` / `@filter.on_llm_response` 的统一模型响应对象 |

### 8.3 决策服务与决策模型（`context.decision`）

导入：`self.context.decision`，模型自 `from astrbot.api.provider import ...`（引入版本：`4.29.4`）

#### `DecisionService` 方法

| 方法签名 | 引入版本 | 说明 |
| --- | --- | --- |
| `async yes_no(self, question: str, *, state: DecisionState \| None=None, threshold: float=0.5, provider_id: str \| None=None, default: bool \| None=None) -> bool` | `4.29.4` | 按概率阈值做结构化是非判断（模型不可用时可回退 `default`；注意 `default` 仅捕获 `DecisionError`，不捕获参数 `ValueError`） |
| `async choose(self, question: str, criteria: Mapping[str, str] \| Sequence[str], *, state: DecisionState \| None=None, provider_id: str \| None=None) -> DecisionChoiceAnswer` | `4.29.4` | 从给定候选项中选择最佳选项并返回完整概率分布 |
| `async ask(self, questions: Mapping[str, DecisionQuestion], state: DecisionState \| None=None, *, provider_id: str \| None=None) -> Mapping[str, DecisionAnswer]` | `4.29.4` | 单次批量询问多个结构化决策问题（混合 Choice / Boolean / Score） |

#### 决策问题、答案与状态类型

| 类型 | 字段 / 定义 | 说明 |
| --- | --- | --- |
| `DecisionChoiceQuestion` | `instructions: str`, `criteria: Mapping[str, str]` | 固定候选项多选问题 |
| `DecisionBooleanQuestion` | `instructions: str`, `criteria: Mapping[str, str] \| None` | 是非概率判断问题（自定义 `criteria` 键仅允许 `"true"` / `"false"` 子集） |
| `DecisionScoreQuestion` | `instructions: str`, `criteria: list[str]` | 按有序等级打分的问题（`criteria` 须为 2–10 项的 `list[str]`，不可传 `tuple`） |
| `DecisionQuestion` | `DecisionChoiceQuestion \| DecisionBooleanQuestion \| DecisionScoreQuestion` | 决策问题联合类型别名 |
| `DecisionChoiceAnswer` | `choice: str`, `probability: float`, `probabilities: Mapping[str, float]`, `confidence: float` | 选择题归一化结果 |
| `DecisionBooleanAnswer` | `probability: float` | 是非题为真的概率（`0.0 ~ 1.0`） |
| `DecisionScoreAnswer` | `score: float`, `legend: Mapping[str, str]`, `probabilities: Mapping[str, float]`, `confidence: float` | 评分题结果与等级图例（`legend` / `probabilities` 的键为字符串索引 `"0"`, `"1"`, ...） |
| `DecisionAnswer` | `DecisionChoiceAnswer \| DecisionBooleanAnswer \| DecisionScoreAnswer` | 决策答案联合类型别名 |
| `DecisionState` | `str \| list[Any] \| dict[str, Any]` | 传入决策模型的上下文状态类型别名 |
| `DecisionError` | `Exception` 子类 | 决策 Provider 不可用或返回非法答案时抛出 |

## 九、编程式 Agent、工具与消息段（`astrbot.api.agents` 全 74 项导出）

导入：`from astrbot.api.agents import ...`（统一公共出口自 `4.30.0`）

### 9.1 `AgentService`、`AgentRun` 与 `AgentSessionStatus`

| 类 / 方法签名 | 引入版本 | 说明 |
| --- | --- | --- |
| `AgentService.async run_turn(self, *, umo: str, input_message: Sequence[InputComponent], send_to_user: bool=True, source_event: AstrMessageEvent \| None=None, conversation_id: str \| None=None, metadata: dict[str, JsonValue] \| None=None, session_id: str \| None=None) -> AgentRun` | `4.30.0` | 通过 `self.context.agent.run_turn(...)` 编程式提交一个 Agent turn（自动管理会话锁与历史；内置 `astrbot` 运行时固定 `streaming=False`，因此不会产生 `TextDelta`/`ReasoningDelta`，请消费 `MessageCompleted`/`OutputReady`/`result.text`；`session_id` 已废弃） |
| `AgentService.register_runtime(self, name: str, runtime: AgentRuntime) -> None` | `4.30.0` | 注册自定义 `AgentRuntime` 实现（重名抛 `ValueError` 且无注销接口，热重载时注意捕获；通过配置 `config["agent"]["runtime"]` 切换生效） |
| `AgentRun.id`（`@property -> str`） | `4.30.0` | 当前运行时 turn 的唯一 ID |
| `AgentRun.done`（`@property -> bool`） | `4.30.0` | 执行与核心输出是否全部结束 |
| `AgentRun.async get_session(self) -> AgentSessionStatus` | `4.30.0` | 异步采样所属 Agent 会话状态 |
| `AgentRun.async result(self) -> TurnResult` | `4.30.0` | 等待 turn 执行与持久化完成并返回终态 `TurnResult` |
| `AgentRun.async events(self) -> AsyncIterator[RuntimeEvent]` | `4.30.0` | 订阅可重放的 `RuntimeEvent` 实时事件流（内置运行时主要产出 `turn.started` / `message.completed` / `output.ready` / `tool.*` / `turn.finished`） |
| `AgentRun.async cancel(self) -> None` | `4.30.0` | 取消当前 turn 并保持会话打开 |
| `AgentRun.async follow_up(self, *, input_message: Sequence[InputComponent], send_to_user: bool \| None=None) -> AgentRun` | `4.30.0` | 在同一会话内排队提交下一个 turn |
| `AgentRun.async steer(self, *, input_message: Sequence[InputComponent]) -> InputReceipt \| None` | `4.30.0` | 向正在运行的 turn 注入中途纠偏指令（若 turn 仍在排队中返回 `None`） |
| `AgentSessionStatus` | 字段 `ref: AgentSessionRef`, `state: SessionState`, `pending_turn_count: int`, `active_turn_id: str \| None` | `AgentRun.get_session()` 返回的会话运行状态快照 |

> 注：`AgentService.close()` 为框架关闭时调用的内部方法，插件不应主动调用。

### 9.2 输入组件、输出组件与媒体引用

| 符号 | 字段 / 签名 | 说明 |
| --- | --- | --- |
| `InputComponent` | `PlainInput \| ImageInput \| FileInput` | 传给 `run_turn()` / `follow_up()` / `steer()` 的输入组件联合类型 |
| `PlainInput` | `type='plain'`, `text: str` | 纯文本输入组件 |
| `ImageInput` | `type='image'`, `path: str \| None`, `url: str \| None`, `text: str \| None` | 图片输入组件（`path` 与 `url` 二选一） |
| `FileInput` | `type='file'`, `path: str \| None`, `url: str \| None`, `text: str \| None` | 文件输入组件（`path` 与 `url` 二选一） |
| `OutputComponent` | `PlainOutput \| ReasoningOutput \| ImageOutput \| FileOutput \| AudioOutput \| VideoOutput \| ExtensionOutput` | Agent turn 产出的结构化输出联合类型 |
| `PlainOutput` | `type='plain'`, `text: str` | 纯文本输出段 |
| `ReasoningOutput` | `type='reasoning'`, `text: str \| None`, `redacted: bool` | 推理思考输出段 |
| `ImageOutput` | `type='image'`, `source: MediaReference` | 图片输出段 |
| `FileOutput` | `type='file'`, `source: MediaReference`, `name: str \| None` | 文件输出段 |
| `AudioOutput` | `type='audio'`, `source: MediaReference` | 音频输出段 |
| `VideoOutput` | `type='video'`, `source: MediaReference` | 视频输出段 |
| `ExtensionOutput` | `type='extension'`, `namespace: str`, `name: str`, `value: JsonValue` | 插件/运行时自定义扩展输出段 |
| `MediaReference` | `PathMedia \| URLMedia \| InlineMedia` | 输出媒体来源联合类型 |
| `PathMedia` | `kind='path'`, `path: str`, `mime_type: str \| None` | 本地文件路径媒体引用 |
| `URLMedia` | `kind='url'`, `url: str`, `mime_type: str \| None` | 远程 URL 媒体引用 |
| `InlineMedia` | `kind='inline'`, `data: str`, `mime_type: str` | 内联 Base64 编码媒体引用 |
| `chain_from_content` | `chain_from_content(content: Sequence[OutputComponent]) -> MessageChain` | 将输出组件转为 `MessageChain`（注意会将 `ReasoningOutput` 转为普通文本，建议优先传 `OutputReady.content` 而非 `result.content` 以防泄露思考过程） |

### 9.3 工具、执行器与运行上下文

| 符号 | 核心字段与方法 | 说明 |
| --- | --- | --- |
| `FunctionTool` | 字段 `name`, `description`, `parameters` (JSON Schema), `handler`, `active`, `is_background_task`, `execution_timeout`；方法 `async call(context: ContextWrapper[TContext], **kwargs) -> ToolExecResult`（`call()` 自 `4.5.2`） | 面向对象定义函数工具的基类（配合 `context.add_llm_tools()` 注册） |
| `ToolSet` | 字段 `tools: list[FunctionTool]`；方法 `empty()`, `add_tool()`, `remove_tool()`, `get_tool()`, `names()`, `merge(other)`, `get_light_tool_set()`, `get_param_only_tool_set()`, `openai_schema()`, `anthropic_schema()`, `google_schema()` | 传给 `llm_generate` / `tool_loop_agent` 的函数工具集合 |
| `ToolExecResult` | `str \| mcp.types.CallToolResult` | `FunctionTool.call()` 返回值类型别名 |
| `BaseFunctionToolExecutor` | `execute(cls, tool: FunctionTool, run_context: ContextWrapper, **tool_args) -> AsyncGenerator` | 自定义函数工具执行器基类 |
| `ContextWrapper` | `context: TContext`, `messages: list[Message]`, `tool_call_timeout: int`, `run_end_reason`, `run_error`, `tools: ToolSet \| None` | Agent 执行上下文包装器（传入 `FunctionTool.call()` 与 `@filter.on_agent_begin`/`on_agent_done`） |
| `AstrAgentContext` | `context: Context`, `event: AstrMessageEvent`, `extra: dict[str, str]`, `permissions: AgentPermissions \| None`, `plugin_tools: ToolSet \| None`, `plugin_skills: list[SkillInfo] \| None`, `agent_session: AgentSessionRef \| None`, `send_to_user: bool` | AstrBot 内置 Agent 运行时上下文载荷（`run_context.context`） |
| `AgentContextWrapper` | `ContextWrapper[AstrAgentContext]` 的类型别名 | 面向内置 Agent 的强类型 `ContextWrapper` |
| `AgentRole` | `MEMBER='member'` / `ADMIN='admin'` | Agent 调用者角色枚举 |
| `AgentPermissions` | 字段 `role: AgentRole`；`@classmethod from_event(event)`、`@property is_admin -> bool` | 本次输入的授权快照（不会跨调用方共享） |
| `Conversation` | `platform_id`, `user_id`, `cid`, `history`, `title`, `persona_id`, `created_at`, `updated_at`, `token_usage` | 对话记录数据模型（亦由 `astrbot.api.provider` 导出） |

### 9.4 对话消息段与内容块（用于 `contexts` 与 `extra_user_content_parts`）

| 符号 | 核心字段与方法 | 说明 |
| --- | --- | --- |
| `Message` | `role: Literal['system', 'user', 'assistant', 'tool']`, `content: str \| list[ContentPart] \| None`, `tool_calls`, `tool_call_id` | 通用对话消息模型 |
| `SystemMessageSegment` | `role='system'`, `content` | 系统提示词消息段 |
| `UserMessageSegment` | `role='user'`, `content` | 用户消息段（常配合 `add_message_pair()` 或 `contexts` 使用） |
| `AssistantMessageSegment` | `role='assistant'`, `content`, `tool_calls` | 助手回复消息段 |
| `ToolCallMessageSegment` | `role='tool'`, `content`, `tool_call_id` | 工具执行结果消息段 |
| `ContentPart` | `type`；方法 `mark_as_temp()`（`>=4.24.2`，标记为仅本轮生效、不持久化进长期历史）、`model_dump_for_context()` | 多模态消息内容块基类 |
| `TextPart` | `type='text'`, `text: str` | 文本内容块（可链式调用 `.mark_as_temp()` 注入临时上下文） |
| `ThinkPart` | `type='think'`, `think: str`, `encrypted: str \| None`；方法 `merge_in_place()` | 模型思考过程内容块 |
| `ImageURLPart` | `type='image_url'`, `image_url: ImageURL`（含 `url` / `id` / `tool_result_index`） | 图片内容块 |
| `AudioURLPart` | `type='audio_url'`, `audio_url: AudioURL`（含 `url`） | 音频内容块 |
| `ToolCall` | `type='function'`, `id: str`, `function: FunctionBody`, `extra_content` | 助手发出的单个函数调用记录 |
| `ToolCallPart` | `arguments_part: str \| None` | 流式工具调用参数增量片段 |

### 9.5 运行时事件、用量统计与自定义 `AgentRuntime` 接口

#### 运行时事件与载荷（`AgentRun.events()`）

| 符号 | `type` / 核心字段 | 说明 |
| --- | --- | --- |
| `RuntimeEvent` | `event_id`, `session: AgentSessionRef`, `turn_id`, `created_at`, `payload: RuntimeEventPayload`；属性 `type -> str` | `AgentRun.events()` 产出的统一事件信封 |
| `RuntimeEventPayload` / `RunnerEventPayload` | 事件载荷联合类型别名 | `RuntimeEventPayload` 覆盖全部 14 种运行时事件；`RunnerEventPayload` 为底层执行器 10 种事件子集 |
| `TurnStarted` | `type='turn.started'` | turn 已获得会话串行槽位并开始执行 |
| `TurnPrepared` | `type='turn.prepared'`, `user_prompt`, `model`, `provider_id`, `persona_id`, `tool_names`, `streaming` | 执行前元数据快照（不含敏感系统提示词） |
| `TextDelta` | `type='text.delta'`, `message_id`, `part_index`, `text` | 助手回复文本增量片段 |
| `ReasoningDelta` | `type='reasoning.delta'`, `message_id`, `part_index`, `text` | 推理思考文本增量片段 |
| `MessageCompleted` | `type='message.completed'`, `message_id`, `content`, `status` | 完整助手消息快照（替代前置增量片段） |
| `OutputReady` | `type='output.ready'`, `target_umo`, `source` (`'tool'` \| `'reply'`), `content` | 面向用户的已就绪输出（可配合 `chain_from_content()` 渲染） |
| `RequestStarted` | `type='request.started'`, `request_id`, `provider_id`, `model`, `streaming`, `scope` | 单次模型 Provider 调用开始 |
| `RequestFinished` | `type='request.finished'`, `request_id`, `status`, `usage`, `error`, `duration_ms` | 单次模型 Provider 调用结束与耗时/用量 |
| `ToolStarted` | `type='tool.started'`, `execution_id`, `call_id`, `name`, `arguments` | 通过校验与钩子后正式进入工具执行 |
| `ToolProgress` | `type='tool.progress'`, `execution_id`, `mode` (`'append'` \| `'replace'`), `content` | 工具执行过程中的进度输出预览 |
| `ToolFinished` | `type='tool.finished'`, `execution_id`, `call_id`, `status`, `content`, `structured_result`, `error`, `exit_code` | 工具执行结束结果 |
| `ToolRejected` | `type='tool.rejected'`, `call_id`, `name`, `arguments`, `content`, `error` | 工具调用在进入执行前被拒绝（如权限不足或参数错误） |
| `UsageUpdated` | `type='usage.updated'`, `usage: TurnUsage`, `metrics: ExecutionMetrics` | 实时更新本轮累计用量与执行指标 |
| `TurnFinished` | `type='turn.finished'`, `result: TurnResult` | 本轮终态事件（保证位于流末尾） |

#### 终态结果、用量与自定义运行时抽象

| 符号 | 核心字段与方法 | 说明 |
| --- | --- | --- |
| `TurnStatus` | `COMPLETED='completed'` / `CANCELLED='cancelled'` / `FAILED='failed'` | turn 或调用的终态枚举 |
| `TurnResult` | `status: TurnStatus`, `content: tuple[OutputComponent, ...]`, `error: RuntimeErrorInfo \| None`, `reason: str`, `usage: TurnUsage`, `metrics: ExecutionMetrics`；属性 `text -> str` | `await run.result()` 返回的最终结果（`result.text` 直接取纯文本回复） |
| `RuntimeErrorInfo` | `code: str`, `message: str` | 稳定错误码与错误文本（不含异常对象） |
| `RuntimeTokenUsage` | `input_tokens`, `output_tokens`, `cached_input_tokens`；属性 `total_tokens` | Token 计数快照（缺失为 `None` 而非 `0`） |
| `ContextUsage` | `tokens: int \| None`, `limit: int \| None` | 当前上下文窗口占用与上限 |
| `TurnUsage` | `tokens: RuntimeTokenUsage`, `source`, `complete: bool`, `context: ContextUsage` | 单轮累计 Token 用量快照 |
| `ExecutionMetrics` | `duration_ms`, `first_token_ms`, `steps` | 耗时、首字延迟与实际模型/工具步数 |
| `AgentConfig` / `StoredAgentConfig` | `runtime`, `config`（`StoredAgentConfig` 另含 `config_id`, `name`, `description`, `enabled`） | 指定 Agent 运行时及其参数的配置模型 |
| `AgentSessionRef` | `runtime: str`, `session_id: str` | 与 UMO 解耦的 Agent 持久化会话地址 |
| `SessionState` | `IDLE='idle'` / `QUEUED='queued'` / `RUNNING='running'` / `CLOSED='closed'` | 运行时会话的可观测状态枚举 |
| `InputReceipt` | `done() -> bool`, `resolve(consumed: bool)` | `steer()` 追加输入是否被持久化消费的取消安全回执 |
| `AgentTurn` | 属性 `done`, `cancellation_requested`；方法 `emit(payload)`, `async events()`, `async result()`, `request_stop()`, `async cancel()`, `async follow_up(input)`, `steer(input)` | 运行时内部单次执行句柄（自定义 `AgentRuntime` 实现时使用） |
| `AgentSession` | 字段 `runtime_name`；属性 `closed`, `pending_turn_count`, `state`；必须实现 `async execute_turn(turn)` 与 `async history()`；另含 `run_turn()` / `cancel_turn()` / `request_stop_turn()` / `steer_turn()` / `wait_for_idle()` / `close()` | 自定义 `AgentRuntime` 须实现的串行会话抽象基类（`run_turn()` 会自动发射 `TurnStarted`、`OutputReady(source="reply")` 与 `TurnFinished`，`execute_turn()` 中**严禁手动发射 `TurnFinished`** 否则抛 `RuntimeError`） |
| `AgentRuntime` | 必须实现 `async open_session(umo, *, session_id=None, options=None, input=None)`（`AgentInput` 位于 `astrbot.core.agent.runtime`）与 `async close()`；可选 `normalize_config()` / `referenced_config_ids()` / `active_turn(umo)` | 自定义第三方 Agent 运行时须实现的顶层抽象基类（通过 `context.agent.register_runtime()` 注册） |

## 十、`Context` 内置管理器逐方法说明

> 以下仅列出插件实际可调用的公开方法并逐项说明；各管理器内部的框架启动/销毁钩子（如 `initialize()`、`start()`、`shutdown()`、`terminate()`、`load_kbs()`、`sync_from_db()`）由 AstrBot 内核托管，插件无需调用。

### 10.1 `context.conversations`（`ConversationManager`，别名 `conversation_manager`）

| 方法签名 | 状态 | 说明 |
| --- | --- | --- |
| `async new_conversation(self, unified_msg_origin: str, platform_id: str \| None=None, content: list[dict] \| None=None, title: str \| None=None, persona_id: str \| None=None) -> str` | 推荐 | 为指定 UMO 新建对话并自动切换为当前对话，返回新 `cid` |
| `async switch_conversation(self, unified_msg_origin: str, conversation_id: str) -> None` | 推荐 | 将指定 UMO 的当前活跃对话切换为 `conversation_id` |
| `async get_curr_conversation_id(self, unified_msg_origin: str) -> str \| None` | 推荐 | 获取指定 UMO 当前活跃的 `cid`（无活跃对话返回 `None`） |
| `async get_conversation(self, unified_msg_origin: str, conversation_id: str, create_if_not_exists: bool=False) -> Conversation \| None` | 推荐 | 按 UMO 与 `cid` 读取单个对话对象（可按需自动创建） |
| `async get_conversations(self, unified_msg_origin: str \| None=None, platform_id: str \| None=None) -> list[Conversation]` | 推荐 | 按 UMO 或 `platform_id` 查询对话列表 |
| `async get_filtered_conversations(self, page: int=1, page_size: int=20, platform_ids: list[str] \| None=None, search_query: str='', include_history: bool=True, **kwargs) -> tuple[list[Conversation], int]` | 推荐 | 分页、按平台与关键字筛选对话，返回 `(对话列表, 总数)` |
| `async update_conversation(self, unified_msg_origin: str, conversation_id: str \| None=None, history: list[dict] \| None=None, title: str \| None=None, persona_id: str \| None=None, token_usage: int \| None=None) -> None` | 推荐 | 更新对话的历史记录、标题、绑定人格或 Token 用量 |
| `async delete_conversation(self, unified_msg_origin: str, conversation_id: str \| None=None) -> None` | 推荐 | 删除指定对话（省略 `conversation_id` 时删除当前对话） |
| `async delete_conversations_by_user_id(self, unified_msg_origin: str) -> None` | 推荐 | 删除指定 UMO 下的全部对话 |
| `async add_message_pair(self, cid: str, user_message: UserMessageSegment \| dict, assistant_message: AssistantMessageSegment \| dict) -> None` | 推荐 | 向指定对话原子追加一对用户消息与助手回复 |
| `async append_message(self, content: str \| list[ContentPart \| dict], *, cid: str, message_id: str \| None=None) -> str` | 推荐（`>=4.30.0`） | 向事件溯源对话追加一条消息事件，返回事件 ID |
| `async append_plugin_event(self, event_type: str, data: dict, *, cid: str, event_id: str \| None=None) -> str` | 推荐（`>=4.30.0`） | 向事件溯源对话写入插件自定义事件（`event_type` 仅允许非空 ASCII `[A-Za-z0-9_.-]`，内部自动加 `"plugin."` 前缀），返回事件 ID |
| `async fork_conversation(self, unified_msg_origin: str, source_event_id: str) -> str` | 推荐（`>=4.30.0`） | 从指定上下文事件节点（取自 `append_message()` 返回值或 `conv.revision.leaf_event_id`，不可传插件事件 ID）分叉出新对话，返回新 `cid`（不会自动切换当前对话） |
| `async create_event_writer(self, conversation_id: str, *, unified_msg_origin: str \| None=None, expected_revision=None, snapshot=None, link_display: bool=True) -> ConversationEventWriter` | 推荐（`>=4.30.0`） | 创建事务性对话事件写入器（`expected_revision` 传 `conv.revision` 可做乐观锁校验，冲突抛 `astrbot.core.db.conversation.ConversationConflictError`） |
| `async get_human_readable_context(self, unified_msg_origin: str, conversation_id: str, page: int=1, page_size: int=10) -> tuple[list[str], int]` | 推荐 | 分页导出人类可读对话文本及**总页数**（轮次按最新在前倒序排列，未配对尾部用户消息与 system/tool 消息被忽略） |
| `register_on_session_deleted(self, callback: Callable[[str], Awaitable[None]]) -> None` | 推荐 | 注册整会话清空时的异步回调（**仅在 `delete_conversations_by_user_id()` 时触发，单个 `delete_conversation()` 不会触发**；无注销接口） |
| `to_legacy_conversation(self, record: ConversationData, include_history: bool=True) -> Conversation` | 兼容 | 将底层事件溯源记录投影为旧版 `Conversation` 结构 |
| `async update_conversation_title(...)` / `async update_conversation_persona_id(...)` | 已废弃 | 请改用 `await update_conversation(..., title=..., persona_id=...)` |

### 10.2 `context.persona_manager`（`PersonaManager`，引入版本 `4.0.0`）

> 所有 CRUD 方法均为异步（需 `await`）。`get_persona()` 在人格不存在时抛出 `ValueError`（不会返回 `None`）。

| 方法签名 | 说明 |
| --- | --- |
| `async get_persona(self, persona_id: str) -> Persona` | 按 `persona_id` 获取人格对象；不存在时抛 `ValueError` |
| `async get_all_personas(self) -> list[Persona]` | 获取全部人格对象列表 |
| `async create_persona(self, persona_id: str, system_prompt: str, begin_dialogs: list[str] \| None=None, tools: list[str \| dict] \| None=None, skills: list[str \| dict] \| None=None, custom_error_message: str \| None=None, folder_id: str \| None=None, sort_order: int=0) -> Persona` | 创建新人格（`"default"` 为保留 ID 禁止创建或删除；`tools`/`skills` 支持名称字符串或范围分组字典） |
| `async update_persona(self, persona_id: str, system_prompt=None, begin_dialogs=None, tools=NOT_GIVEN, skills=NOT_GIVEN, custom_error_message=NOT_GIVEN) -> Persona` | 更新已有人格（注意 `tools`/`skills`/`custom_error_message` 显式传 `None` 会清空原值，不修改时须省略该参数） |
| `async delete_persona(self, persona_id: str) -> None` | 删除指定人格（禁止删除 `"default"`） |
| `get_persona_v3_by_id(self, persona_id: str \| None) -> Personality \| None` | 同步从缓存按 ID 获取兼容 v3 格式的 `Personality`（`TypedDict`，用下标访问；不存在返回 `None`） |
| `async get_default_persona_v3(self, umo: str \| MessageSession \| None=None) -> Personality` | 异步解析指定 UMO（或全局默认）生效的人格 `Personality` |
| `async resolve_selected_persona(self, *, umo: str \| MessageSession, platform_name: str) -> tuple[str \| None, Personality \| None, bool]` | 按会话配置解析人格，返回 `(persona_id, personality, use_webchat_special_default)`（WebChat 默认返回 `("_chatui_default_", None, True)`；禁用人格返回 `("[%None]", None, False)`） |
| `get_v3_persona_data(self) -> tuple[list[dict], list[Personality], Personality]` | 同步获取 v3 兼容人格字典列表、`Personality` 列表与默认人格 |
| `async get_personas_by_folder(self, folder_id: str \| None=None) -> list[Persona]` | 查询指定文件夹下的人格列表（`None` 表示根目录） |
| `async move_persona_to_folder(self, persona_id: str, folder_id: str \| None) -> Persona \| None` | 将人格移动到指定文件夹（`folder_id` 取 `PersonaFolder.folder_id` UUID 字符串，非整型 `id`） |
| `async create_folder(self, name: str, parent_id: str \| None=None, description: str \| None=None, sort_order: int=0) -> PersonaFolder` | 创建人格分组文件夹（返回 `PersonaFolder`，标识字段为 `folder_id`） |
| `async get_folder(self, folder_id: str) -> PersonaFolder \| None` | 获取单个文件夹信息 |
| `async get_folders(self, parent_id: str \| None=None) -> list[PersonaFolder]` | 获取指定父目录下的直接子文件夹（`parent_id=None` 仅返回根目录文件夹） |
| `async get_all_folders(self) -> list[PersonaFolder]` | 获取全部人格文件夹 |
| `async update_folder(self, folder_id: str, name=None, parent_id=NOT_GIVEN, description=NOT_GIVEN, sort_order=None) -> PersonaFolder \| None` | 更新文件夹（`parent_id=None` / `description=None` 会清空该字段，省略则保持不变） |
| `async delete_folder(self, folder_id: str) -> None` | 删除文件夹（将其下直接人格与子文件夹移回根目录，不级联删除） |
| `async batch_update_sort_order(self, items: list[dict]) -> None` | 批量更新排序权重（每项格式 `{"id": str, "type": "persona" \| "folder", "sort_order": int}`） |
| `async get_folder_tree(self) -> list[dict]` | 获取嵌套树形文件夹目录（节点含 `folder_id`/`name`/`parent_id`/`description`/`sort_order`/`children`） |

### 10.3 `context.kb_manager`（`KnowledgeBaseManager`）与 `KBHelper`（引入版本 `4.5.0`）

#### `KnowledgeBaseManager` 方法

| 方法签名 | 说明 |
| --- | --- |
| `async create_kb(self, kb_name: str, description=None, emoji=None, embedding_provider_id=None, rerank_provider_id=None, chunk_size=None, chunk_overlap=None, top_k_dense=None, top_k_sparse=None, top_m_final=None) -> KBHelper` | 创建新知识库并初始化向量库，返回 `KBHelper`（**`embedding_provider_id` 必填**，为 `None` 会抛 `ValueError`） |
| `async get_kb(self, kb_id: str) -> KBHelper \| None` | 按 `kb_id` 获取知识库操作对象 `KBHelper` |
| `async get_kb_by_name(self, kb_name: str) -> KBHelper \| None` | 按知识库名称获取 `KBHelper` |
| `async list_kbs(self) -> list[KnowledgeBase]` | 列出全部已创建的知识库元数据 |
| `async update_kb(self, kb_id: str, kb_name: str, ...) -> KBHelper \| None` | 更新知识库（注意**省略 `rerank_provider_id` 会用默认 `None` 清除原重排模型**，须显式传回原值） |
| `async delete_kb(self, kb_id: str) -> bool` | 删除知识库及其关联文档与向量索引 |
| `async retrieve(self, query: str, kb_names: list[str], top_k_fusion: int=20, top_m_final: int=5, locale: str \| None=None) -> dict \| None` | 跨知识库融合检索（`kb_names` 优先匹配名称其次匹配 `kb_id`）：无匹配知识库返回 `{}`、0 命中返回 `None`、全初始化失败抛 `ValueError`、命中返回 `{"context_text": str, "results": [{"chunk_id", "doc_id", "kb_id", "kb_name", "doc_name", "chunk_index", "content", "score", "char_count"}]}` |
| `async upload_from_url(self, kb_id: str, url: str, chunk_size: int=512, chunk_overlap: int=50, batch_size: int=32, tasks_limit: int=3, max_retries: int=3, progress_callback=None) -> KBDocument` | 抓取网页 URL 并分块向量化写入指定知识库（需在全局配置中配置 `provider_settings.websearch_tavily_key`，否则抛 `ValueError`） |

#### `KBHelper` 实例方法（由 `create_kb` / `get_kb` / `get_kb_by_name` 返回）

| 方法 / 属性签名 | 说明 |
| --- | --- |
| `kb` / `vec_db` / `init_error`（属性） | 知识库元数据 `KnowledgeBase`、底层向量库 `FaissVecDB` 与初始化异常（调用读写方法前建议先判 `helper.init_error is None`） |
| `async upload_document(self, file_name: str, file_content: bytes \| None, file_type: str, chunk_size: int=512, chunk_overlap: int=50, batch_size: int=32, tasks_limit: int=3, max_retries: int=3, progress_callback=None, pre_chunked_text: list[str] \| None=None) -> KBDocument` | 上传文档并向量入库（`file_type` 须为**不带点的小写扩展名**如 `"md"`/`"txt"`/`"pdf"`/`"docx"`/`"xlsx"`，且 `file_name` 须包含对应后缀；`progress_callback` 须为 `async def cb(stage, current, total)`；传 `pre_chunked_text` 时 `file_content` 可为 `None`） |
| `async upload_from_url(self, url: str, chunk_size: int=512, chunk_overlap: int=50, ..., enable_cleaning: bool=False, cleaning_provider_id: str \| None=None) -> KBDocument` | 抓取 URL 并入库（可选用 LLM 对抓取正文做清洗） |
| `async list_documents(self, offset: int=0, limit: int=100, search: str \| None=None) -> list[KBDocument]` | 分页列出当前知识库中的文档（支持按名搜索） |
| `async count_documents(self, search: str \| None=None) -> int` | 统计当前知识库中的文档总数 |
| `async get_document(self, doc_id: str) -> KBDocument \| None` | 按文档 ID 获取单个文档元数据 |
| `async delete_document(self, doc_id: str) -> None` | 删除文档及其全部文本块和向量数据 |
| `async get_chunks_by_doc_id(self, doc_id: str, offset: int=0, limit: int=100) -> list[dict]` | 分页获取指定文档下的所有文本块及元数据 |
| `async get_chunk_count_by_doc_id(self, doc_id: str) -> int` | 获取指定文档的分块总数 |
| `async delete_chunk(self, chunk_id: str, doc_id: str) -> None` | 删除单个文本块及其向量记录 |
| `async refresh_kb(self) -> None` / `async refresh_document(self, doc_id: str) -> None` | 重新同步知识库或单个文档的统计元数据 |
| `async get_ep(self) -> EmbeddingProvider` / `async get_rp(self) -> RerankProvider \| None` | 获取当前知识库绑定的嵌入模型与可选重排模型实例 |
| `async delete_vec_db(self) -> None` | 删除当前知识库对应的本地向量数据库文件 |

### 10.4 `context.cron_manager`（`CronJobManager`，引入版本 `4.14.0`）

| 方法签名 | 说明 |
| --- | --- |
| `async add_basic_job(self, *, name: str, cron_expression: str, handler: Callable[..., Any \| Awaitable[Any]], description: str \| None=None, timezone: str \| None=None, payload: dict \| None=None, enabled: bool=True, persistent: bool=False) -> CronJob` | 注册定时执行 Python 回调的任务（同步/异步回调均支持，通过 `handler(**payload)` 解包；内存回调重启后失效，请在 `terminate()` 中删除；5 位标准 crontab 表达式） |
| `async add_active_job(self, *, name: str, cron_expression: str \| None, payload: dict, description: str \| None=None, timezone: str \| None=None, enabled: bool=True, persistent: bool=True, run_once: bool=False, run_at: datetime \| None=None) -> CronJob` | 注册持久化主动触发任务（**`payload` 必须包含 `"session": umo_str`**，可选 `"note"` / `"origin"` / `"sender_id"` / `"allow_admin_role"`；一次性任务需 `run_once=True` + `cron_expression=None` + `run_at=datetime(...)`，触发后自动删除） |
| `async update_job(self, job_id: str, **kwargs) -> CronJob \| None` | 更新已有任务（接受 `name`/`cron_expression`/`timezone`/`payload`/`description`/`enabled`/`persistent`/`run_once`/`status`/`next_run_time`/`last_run_at`/`last_error`，**不接受 `run_at`**，修改一次性时间需改 `payload["run_at"]`） |
| `async delete_job(self, job_id: str) -> None` | 停止并删除指定定时任务（`job_id` 取 `CronJob.job_id` UUID） |
| `async list_jobs(self, job_type: str \| None=None) -> list[CronJob]` | 列出定时任务（`job_type` 取 `"basic"` / `"active_agent"` / `None`） |
| `get_next_run_time(self, job_id: str) -> datetime \| None` | 查询指定任务实时下一次计划执行时间（刚创建时请用此方法而非 `job.next_run_time`） |
| `async run_job_now(self, job_id: str) -> None` | 立即手动触发一次指定任务（忽略 `enabled` 状态，且不会删除 `run_once` 任务） |

### 10.5 `context.message_history_manager`（`PlatformMessageHistoryManager`，引入版本 `4.0.0`）

| 方法签名 | 说明 |
| --- | --- |
| `async insert(self, platform_id: str, user_id: str, content: dict, sender_id: str \| None=None, sender_name: str \| None=None, turn_id: str \| None=None, max_messages: int \| None=None) -> PlatformMessageHistory` | 写入一条平台消息历史（群聊场景 `user_id` 传 `event.unified_msg_origin`，WebChat 传 `session_id`；`content` 为 `{"type": "user" \| "bot", "message": [...]}`） |
| `async insert_message_chain(self, platform_id: str, user_id: str, message_chain: MessageChain, role: str, sender_id: str \| None=None, sender_name: str \| None=None, max_messages: int \| None=None) -> PlatformMessageHistory \| None` | 将 `MessageChain` 序列化并持久化到历史（`>=4.27.0`；`role` 须传 `"user"` 或 `"bot"`，非 `"assistant"`） |
| `async get(self, platform_id: str, user_id: str, page: int=1, page_size: int=200) -> list[PlatformMessageHistory]` | 分页查询历史消息（返回最新页并按时间升序排列） |
| `async count(self, platform_id: str, user_id: str) -> int` | 统计指定会话的历史消息条数（`>=4.29.0`） |
| `async update(self, message_id: int, content: dict \| None=None, turn_id: str \| None=None) -> None` | 更新指定历史消息的内容或关联 `turn_id` |
| `async delete(self, platform_id: str, user_id: str, offset_sec: int=86400) -> None` | **注意窗口方向**：删除**最近 `offset_sec` 秒内**（`created_at >= now - offset_sec`）的记录而非早于该时间的记录；清空全部需传极大值（如 `99999999`） |
| `async delete_by_id(self, message_id: int) -> None` | 按主键 ID 删除单条历史消息 |

### 10.6 `context.get_llm_tool_manager()`（`FunctionToolManager`）

> 注意：自 AstrBot `v4.30.0` 起，MCP 工具统一使用 `mcp__<server>__<tool>` 命名规范（在筛选、启停工具或在 `@filter.on_using_llm_tool` 中匹配工具名时请以此为准）。

| 方法 / 属性签名 | 说明 |
| --- | --- |
| `get_func(self, name: str) -> FunctionTool \| None` | 按名称查找已注册的函数工具（优先返回已激活项，回退到未激活项；建议检查 `tool.active`） |
| `get_full_tool_set(self) -> ToolSet` | 获取全部已注册插件工具与 MCP 工具的 `ToolSet`（**包含 `active=False` 的未激活工具**，传入 `llm_generate`/`tool_loop_agent` 前建议自行过滤 `[t for t in ... if t.active]`） |
| `get_registered_tools(self) -> list[FunctionTool]` | 获取去重前的全部已注册工具列表 |
| `empty(self) -> bool` | 检查当前是否没有任何已注册工具 |
| `get_func_desc_openai_style(...)` / `get_func_desc_anthropic_style()` / `get_func_desc_google_genai_style()` | 分别导出**已激活**工具的 OpenAI / Anthropic / Google GenAI 风格 Schema |
| `mcp_server_runtime_view`（属性） | 只读 `MappingProxyType[str, _MCPServerRuntime]`（含 `.name` / `.client.tools` / `.client.active` / `.client.server_errlogs`） |
| `mcp_client_dict`（属性） | 只读查看已连接的 MCP 客户端映射 |
| `async enable_mcp_server(self, name: str, config: dict, ...)` / `async disable_mcp_server(self, name: str \| None=None, timeout: float=10)` | 动态启停 MCP 服务器（stdio 模式须传白名单 `command` 与可选 `args`/`env`；远程模式传 `url` 与可选 `transport`/`headers`/`timeout`；**调用 `disable_mcp_server()` 不传 `name` 会断开全部 MCP 服务**） |
| `async test_mcp_server_connection(config: dict) -> list[str]` | 测试 MCP 配置连通性并返回其暴露的工具名列表 |
| `load_mcp_config()` / `save_mcp_config(config: dict) -> bool` | 读取或保存 `mcp_server.json` 配置 |

### 10.7 跨插件服务 `context.service` 与服务契约（`astrbot.api.star`，引入版本 `4.30.4`）

> 详细用法与服务契约规范见[插件服务](./plugin-services.md)。

| 符号 / 方法签名 | 说明 |
| --- | --- |
| `context.service.provide(self, *registrations: tuple[type[object], object]) -> None` | 按 `@service_contract` 协议类型批量注册本插件向外提供的服务实现（**仅可在 `Star.initialize()` 内调用**，否则抛 `RuntimeError`） |
| `context.service.attach(self, component: object) -> None` | 将带有 `@requires_services(...)` 声明的组件挂载到服务注册表（**仅可在 `Star.initialize()` 内调用**） |
| `async context.service.require(self, plugin_id: str, service_id: str, *, timeout: float=5) -> object` | 按提供方 `plugin_id`（`author/name`）与 `service_id` 异步获取服务句柄（在 `initialize`/`terminate`/`on_plugin_loaded`/`on_plugin_unloaded` 内不等待、未就绪立即抛 `ServiceUnavailableError`） |
| `context.service.probe(self, plugin_id: str, service_id: str) -> bool` | 非阻塞探测某跨插件服务当前是否已就绪 |
| `@service_contract(service_id: str)` | 装饰直接继承 `typing.Protocol` 的契约类（仅允许公开 `async` 方法，含同步方法/属性会抛 `ValueError`） |
| `@requires_services(requirements: Sequence[ServiceRequirement])` | 装饰消费者组件类（`plugin_id` 须小写；服务丢失时框架会 `delattr` 对应字段，建议在类上给默认值 `= None`；`on_services_ready`/`on_services_lost` 须为 `async def`） |
| `ServiceRequirement` | 不可变数据类，字段 `field: str`（不可 `__` 开头）、`plugin_id: str`、`service_id: str`（位于 `astrbot.api.star`） |
| `ServiceUnavailableError` | 跨插件服务不可获取或提供方已卸载时抛出的异常类（位于 `astrbot.api.star`） |

### 10.8 其他内置管理器速查

| 管理器 | 常用方法与属性 | 说明 |
| --- | --- | --- |
| `context.html_renderer` | `async render_custom_template(tmpl_str, tmpl_data, return_url=False, options=None, endpoint=None)`、`async render_t2i(text, use_network=True, return_url=False, template_name=None, endpoint=None)` | 底层渲染器（注意默认 `return_url=False`，与 `Star.html_render()`/`text_to_image()` 相反；需自定义 `endpoint` 或脱离 `Star` 实例时直调） |
| `context.platform_manager` | `get_insts() -> list[Platform]`、`get_all_stats() -> dict`（含 `platforms` 与 `summary` 键）、`async load_platform(config)`、`async reload(config)`、`async terminate_platform(platform_id)` | 管理所有运行中的消息平台适配器实例与运行状态统计 |
| `context.provider_manager` | `get_insts()`、`async get_using_provider_async(provider_type, umo=None)`（仅支持 `CHAT_COMPLETION`/`STT`/`TTS`/`DECISION`，传 `EMBEDDING`/`RERANK` 抛 `ValueError`）、`async get_provider_by_id(provider_id)`（注意为异步）、`async set_provider(provider_id, provider_type, umo=None)`、`register_provider_change_hook(hook)`（**`hook` 须为同步函数** `(provider_id, provider_type, umo) -> None`，异步回调不会被 await）；属性 `provider_insts` / `stt_provider_insts` / `tts_provider_insts` / `embedding_provider_insts` / `rerank_provider_insts` / `decision_provider_insts` | 获取或监听各类型 Provider 实例与切换事件 |
| `context.astrbot_config_mgr` | `get_conf(umo) -> AstrBotConfig`（无默认参数；处理器内返回只读快照）、`default_conf`（属性）、`g(umo=None, key=None, default=None)`（**首个参数是 `umo` 而非 `key`**，仅支持顶层键）、`get_conf_info(umo, *, follow_route=False)`、`get_conf_list()` | 按 UMO 读取会话级配置 |

## 十一、插件 Web API 与多轮会话工具（`astrbot.api.web` & `astrbot.api.util`）

### 11.1 `astrbot.api.web`（全部 10 项导出，引入版本 `4.26.0`）

> 配合 `context.register_web_api(route, handler, methods, desc)` 为独立插件页面或外部系统提供后端接口。所有路由统一挂在 `/api/v1/plugins/extensions/<route>` 且强制要求 Dashboard JWT 或含 `plugin` scope 的 OpenAPI Key；仅支持 `GET`/`POST`/`PUT`/`PATCH`/`DELETE` 与 `<name>`/`<path:name>` 路径参数；处理器签名只接收 `(**path_params)`（切勿声明 `request` 形参）；插件卸载或重载**不会自动清理已注册路由**，需在 `terminate()` 中从 `self.context.registered_web_apis` 移除。

导入：`from astrbot.api.web import request, json_response, error_response, file_response, stream_response`

| 导出符号 | 属性 / 方法签名 | 说明 |
| --- | --- | --- |
| `request`（`PluginRequestProxy` 实例） | 属性 `method`, `path`, `headers`, `cookies`, `content_type`, `client_host`, `path_params`, `plugin_name`, `username`, `query: PluginMultiDict[str]`；异步方法 `await body() -> bytes`, `await json(default=None)`, `await form() -> PluginMultiDict[str]`, `await files() -> PluginMultiDict[PluginUploadFile]` | 绑定到当前异步请求上下文的代理对象（**在 `stream_response()` 异步生成器内部访问会抛 `RuntimeError`**，须在返回流式响应前先读取完毕） |
| `PluginRequest` / `PluginRequestProxy` | 同上（供类型标注与自定义测试构造） | 插件 Web 请求具体封装类与其上下文代理类 |
| `PluginMultiDict` | `get(key, default=None, type=None)`、`getlist(key)`、`keys()`、`values()`、`items()` | 保留重复键的请求参数容器（重复键时 `get()` 返回**最后一个**值） |
| `PluginUploadFile` | `async save(destination, *, max_bytes=None) -> int`、`async read(size=-1) -> bytes`、`async write(data)`、`async seek(offset)`、`async close()` | 上传文件封装对象（`filename` 可能为 `None`；`save()` 不会自动创建父目录，需先 `mkdir(parents=True, exist_ok=True)`） |
| `json_response` | `json_response(data=None, *, status_code=200, headers=None) -> JSONResponse` | 构造标准 JSON 响应（`data=None` 时返回 `{}`） |
| `error_response` | `error_response(message: str, *, status_code=400, data=None, headers=None) -> JSONResponse` | 构造插件桥接规范的错误 JSON 响应 |
| `file_response` | `file_response(path: str \| Path, *, filename=None, content_type=None, headers=None) -> FileResponse` | 构造文件下载响应 |
| `stream_response` | `stream_response(content, *, content_type='text/event-stream', status_code=200, headers=None) -> StreamingResponse` | 构造流式响应（默认 SSE `text/event-stream`；读取 `request.*` 必须在返回前完成） |
| `bind_request_context` | `bind_request_context(request_: PluginRequest)` | 上下文管理器：将 `PluginRequest` 绑定到当前 `contextvars`（主要用于单元测试或内部调度） |

### 11.2 `astrbot.api.util`（全部 6 项导出，统一收口于 `4.30.0`）

导入：`from astrbot.api.util import session_waiter, SessionController, SessionFilter, get_astrbot_data_path, get_astrbot_plugin_data_path`

| 导出符号 | 核心签名与方法 | 引入版本 | 说明 |
| --- | --- | --- | --- |
| `@session_waiter` | `session_waiter(timeout: int=30, record_history_chains: bool=False)` | `3.4.36` | 装饰 2 参数异步回调 `(controller, event)` 为多轮会话等待器（**不可装饰带 `self` 的类方法**，通常作为内层闭包定义；外层 `await waiter_fn(event)` 忽略额外参数且恒返回 `None`，需通过闭包变量传回结果） |
| `SessionController` | `stop(error: Exception \| None=None)`、`keep(timeout: float=0, reset_timeout: bool=False)`、`get_history_chains() -> list[list[BaseMessageComponent]]`；属性 `timeout`, `ts`, `current_event`, `history_chains` | `3.4.36` | 会话控制器：`stop(error=...)` 可向外层重抛异常；**`keep(reset_timeout=True)` 若省略 `timeout`（默认 `0`）会立即结束会话**，续期必须显式传 `timeout > 0` |
| `SessionFilter` | `filter(self, event: AstrMessageEvent) -> str` | `3.4.36` | 自定义会话归属键基类（全局 `USER_SESSIONS` 跨插件跨平台共享，自定义键务必包含 `event.get_platform_id()` 且不可返回空串 `""`） |
| `SessionWaiter` | 多轮会话等待器底层管理器类 | `3.4.36` | 一般通过 `@session_waiter` 装饰器使用，无需直接实例化 |
| `get_astrbot_data_path` | `get_astrbot_data_path() -> str` | `<=3.4.0` | 返回 AstrBot 全局 `data/` 目录路径字符串 `str`（遵循 `ASTRBOT_ROOT` 环境变量，切勿硬编码 `./data`） |
| `get_astrbot_plugin_data_path` | `get_astrbot_plugin_data_path() -> str` | `4.10.3` | 返回插件数据根目录 `data/plugin_data/` 字符串 `str`（单插件目录优先用 `StarTools.get_data_dir()`） |

## 十二、平台适配器接口（`astrbot.api.platform`）

导入：`from astrbot.api.platform import Platform, PlatformMetadata, AstrBotMessage, AstrMessageEvent, MessageMember, Group, MessageSession, MessageType, register_platform_adapter`（该模块亦重导出全部 `message_components`）

| 符号 | 核心签名 / 字段与方法 | 引入版本 | 说明 |
| --- | --- | --- | --- |
| `@register_platform_adapter` | `register_platform_adapter(adapter_name: str, desc: str, default_config_tmpl: dict \| None=None, adapter_display_name: str \| None=None, logo_path: str \| None=None, support_streaming_message: bool=True, i18n_resources: dict[str, dict] \| None=None, config_metadata: dict \| None=None, support_ui_interaction: bool=False)` | `<=3.4.0` | 注册自定义消息平台适配器类（`support_streaming_message` 默认 `True`——非流式平台须在装饰器和 `self.meta()` **两处均显式设 `False`** 并覆写 `send_streaming`；`logo_path` 相对于适配器 `.py` 文件目录解析；`config_metadata`/`i18n_resources` 须配非空 `default_config_tmpl` 且键名建议加 `<adapter_name>_` 前缀） |
| `Platform` | 必须实现：`run()`（主循环）、`meta() -> PlatformMetadata`；常用覆盖：`async send_by_session(session, message_chain)`、**同步 `def create_event(message)`**（`>=4.26.0`，不可为 `async def`）、`async terminate()`、`get_client()`、`async webhook_callback(request)`（参数为 `DashboardRequest`）、`unified_webhook() -> bool`；内置方法/属性：`commit_event(event)`、`status`、`errors`、`last_error`、`record_error(msg, tb)`、`clear_errors()`、`get_stats()`、`client_self_id` | `<=3.4.0` | 消息平台适配器抽象基类；子类 `__init__` 必须调用 `super().__init__(platform_config, event_queue)` |
| `PlatformMetadata` | `name: str`, `description: str`, `id: str`（三者必填），可选 `default_config_tmpl`, `adapter_display_name`, `logo_path`, `support_streaming_message`, `support_proactive_message`, `i18n_resources`, `config_metadata`, `support_ui_interaction` | `<=3.4.0` | 平台适配器元信息对象（`self.meta()` 不会自动继承装饰器的 `support_streaming_message` 等标志） |
| `AstrBotMessage` | `type: MessageType`, `self_id`, `session_id`, `message_id`, `sender: MessageMember`, `group: Group \| None`, `group_id`（可读写属性）, `message: list[BaseMessageComponent]`, `message_str: str`, `raw_message: object`, `timestamp: int` | `<=3.4.0` | 平台无关的统一入站消息对象 |
| `MessageMember` | `user_id: str`, `nickname: str \| None` | `<=3.4.0` | 发送者 / 群成员信息 |
| `Group` | `group_id: str`, `group_name`, `group_avatar`, `group_owner`, `group_admins`, `members`, `member_count` | `3.5.0` | 群组信息对象（除 `group_id` 外其余字段均可为 `None`；跨平台丰富群信息自 `4.28.0`） |
| `MessageSession` | `platform_name`, `message_type: MessageType`, `session_id`（`platform_id` 为 `init=False` 只读字段，构造时传 `platform_name=<platform_id>`）；静态方法 `from_str(session_str)`；`str(session)` 输出 UMO | `<=3.4.0` | 结构化会话标识，与 UMO 字符串双向互转 |
| `MessageType` | `GROUP_MESSAGE='GroupMessage'` / `FRIEND_MESSAGE='FriendMessage'` / `OTHER_MESSAGE='OtherMessage'` | `<=3.4.0` | 消息会话类型枚举 |

## 十三、其他插件目录约定与扩展能力

| 能力 | 引入版本 | 说明 |
| --- | --- | --- |
| 随插件提供 `skills/` 目录 | `4.24.2` | 在插件目录下提供 `skills/<name>/SKILL.md` 或 `skills/SKILL.md`，自动纳入 Skill Manager |
| 插件国际化 `.astrbot-plugin/i18n/` | `4.24.2` | 为 `metadata`、`config` 与 `views` 提供按 locale 分组的 JSON 翻译 |
| 独立插件页面 `plugin_page` | `4.24.2` | 通过 `views/<name>/index.html`（兼容 `pages/`）+ `window.AstrBotPluginView` 前端桥接对象在 WebUI 展示独立页面 |
| ChatUI 交互卡片与工作台视图 | `4.30.0` | `chat_message` / `chat_workbench` / `chat_workbench_with_launcher` 视图 + `event.view_result()` + `@filter.ui_action` |
| 跨平台交互按钮 `ActionRow` / `Button` | `4.29.4` | 消息链中发送按钮并通过 `@filter.button_action` 处理点击回调 |
| `ProviderRequest.extra_user_content_parts` | `4.10.3` | 向用户消息追加临时上下文块（`TextPart.mark_as_temp()` 自 `4.24.2`） |
| 插件根目录 `CHANGELOG.md` | `4.11.2` | 在插件详情页和更新弹窗中直接展示版本更新日志 |
| 插件根目录 `requirements.txt` / `logo.png` | `<=3.4.0` | 安装/加载时自动安装 Python 依赖，并在插件列表与市场展示图标 |
| Python 运行时要求 `>= 3.12` | `4.30.0` | AstrBot `>=4.30.0` 强制要求 Python `3.12+` 运行环境 |
| 统一 MCP 工具命名 `mcp__<server>__<tool>` | `4.30.0` | MCP 工具名统一以 `mcp__<server>__<tool>` 注册，影响工具查询、启停与钩子匹配 |

### 13.1 前端视图桥接 API（`window.AstrBotPluginView`，别名 `window.AstrBotPluginPage`）

> 适用于 `views/<name>/index.html`（引入版本：`4.24.2` 起支持 `plugin_page` 与 Web API 桥接，`4.30.0` 起新增 `view.*` 与 `chat.*`）。宿主同时自动设置 `data-theme="dark|light"` 及 CSS 主题变量 `--astrbot-color-{primary,secondary,on-primary,text,text-secondary,background,surface,border,error}`。

| 方法签名 | 适用视图类型 | 说明 |
| --- | --- | --- |
| `await ready() -> Context` | 全部 | 等待宿主上下文就绪（`chat_message` 视图会自动启用 `ResizeObserver` 同步卡片高度，范围 `80px–1000px`；常驻工作台 `ready()` 可能先以 `sessionId: undefined` 解析，请订阅 `onContext()` 获取最新会话） |
| `getContext() -> Context \| null` / `onContext(handler) -> unsubscribe` | 全部 | 读取（`ready()` 前返回 `null`）或监听宿主上下文变更（主题、语言、`sessionId`、`target`、`pageName`、`view` 等） |
| `getLocale()` / `getI18n()` / `t(key, fallback)` | 全部 | 读取当前语言、视图翻译词典并按 key 翻译文本 |
| `view.subscribe(handler) -> unsubscribe` | `chat_message` / 消息创建的 `chat_workbench*` | 订阅当前交互视图持久化快照更新（快照含 `id` / `revision` / `data`；注册视图名见 `context.pageName`） |
| `await view.action(actionId, data=null)` | `chat_message` / 消息创建的 `chat_workbench*` | 触发后端 `@filter.ui_action(actionId)` 并自动回写最新视图快照 |
| `await chat.fill(text)` / `await chat.send(text)` | 常驻 `chat_workbench_with_launcher` | 向当前 ChatUI 输入框填充文本或直接代用户发送消息（由消息打开的带 `context.view` 工作台不可调用） |
| `await apiGet(endpoint, params)` / `await apiPost(endpoint, body)` | `plugin_page` / 常驻 `chat_workbench_with_launcher` | 调用本插件通过 `context.register_web_api()` 注册的 GET / POST 后端接口（消息卡片中调用会抛 `UNSUPPORTED_CAPABILITY`） |
| `await upload(endpoint, file)` / `await download(endpoint, params, filename)` | `plugin_page` / 常驻 `chat_workbench_with_launcher` | 向插件 Web API 上传 `File` 对象或触发文件下载 |
| `await subscribeSSE(endpoint, handlers, params)` / `await unsubscribeSSE(subId)` | `plugin_page` / 常驻 `chat_workbench_with_launcher` | 订阅或取消插件 `stream_response()` 的 SSE 事件流（`handlers` 支持 `onOpen` / `onMessage` / `onClose` / `onError`） |
