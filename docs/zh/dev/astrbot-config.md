---
outline: deep
---

# AstrBot 配置文件

## data/cmd_config.json

AstrBot 的配置文件是一个 JSON 格式的文件。AstrBot 会在启动时读取这个文件，并根据文件中的配置来初始化 AstrBot，其路径位于 `data/cmd_config.json`。

> 在 AstrBot v4.0.0 版本及之后，我们引入了[多配置文件](https://blog.astrbot.app/posts/what-is-changed-in-4.0.0/#%E5%A4%9A%E9%85%8D%E7%BD%AE%E6%96%87%E4%BB%B6)的概念。`data/cmd_config.json` 作为默认配置文件 `default`。其他您在 WebUI 新建的配置文件会存储在 `data/config/` 目录下，以 `abconf_` 开头。

WebUI 中，按机器人或会话使用的行为配置（含文本转图像）在 `配置文件` 页面管理；全局运行、日志、网络和 WebUI 安全等配置在 `系统设置` 页面管理。模型连接和机器人连接分别在 `模型提供商` 和 `机器人` 页面管理。

AstrBot 默认配置如下：

```jsonc
{
    "config_version": 6,
    "platform_settings": {
        "locale": "zh-CN",
        "unique_session": false,
        "rate_limit": {
            "time": 60,
            "count": 30,
            "strategy": "stall" // stall, discard
        },
        "bot_loop_guard": {
            "enable": false,
            "time": 120,
            "count": 8,
            "cooldown": 300
        },
        "reply_prefix": "",
        "forward_threshold": 1500,
        "enable_id_white_list": true,
        "id_whitelist": [],
        "id_blacklist": [],
        "id_whitelist_log": true,
        "wl_ignore_admin_on_group": true,
        "wl_ignore_admin_on_friend": true,
        "reply_with_mention": false,
        "reply_with_quote": false,
        "path_mapping": [],
        "segmented_reply": {
            "enable": false,
            "only_llm_result": true,
            "interval_method": "random",
            "interval": "1.5,3.5",
            "log_base": 2.6,
            "words_count_threshold": 150,
            "split_mode": "regex", // regex 或 words
            "regex": "(?>“[^”]*”|\\[[^\\]]*\\]|「[^」]*」|（[^）]*）|[^。])*?。|[\\s\\S]+\\Z",
            "split_words": ["。", "？", "！", "~", "…"],
            "content_cleanup_rule": "[。.]+(?=\\s*\\Z)"
        },
        "no_permission_reply": true,
        "empty_mention_waiting": true,
        "empty_mention_waiting_need_reply": true,
        "friend_message_needs_wake_prefix": false,
        "ignore_bot_self_message": false,
        "ignore_at_all": false
    },
    "provider_sources": [],
    "provider": [],
    "provider_settings": {
        "enable": true,
        "default_image_caption_provider_id": "",
        "image_caption_prompt": "Please describe the image using Chinese.",
        "provider_pool": ["*"],
        "wake_prefix": "",
        "web_search": false,
        "websearch_provider": "tavily",
        "websearch_tavily_key": [],
        "websearch_bocha_key": [],
        "websearch_brave_key": [],
        "websearch_baidu_app_builder_key": "",
        "websearch_firecrawl_key": [],
        "websearch_exa_key": [],
        "websearch_anysearch_key": [],
        "websearch_deepseek_key": [],
        "websearch_serpapi_key": [],
        "web_search_link": false,
        "display_reasoning_text": false,
        "identifier": false,
        "group_name_display": false,
        "datetime_system_prompt": true,
        "persona_pool": ["*"],
        "prompt_prefix": "{{prompt}}",
        "streaming_response": false,
        "show_tool_use_status": false,
        "show_tool_call_result": false,
        "buffer_intermediate_messages": false,
        "max_quoted_fallback_images": 20,
        "quoted_message_parser": {
            "max_component_chain_depth": 4,
            "max_forward_node_depth": 6,
            "max_forward_fetch": 32,
            "warn_on_action_failure": false
        },
        "unsupported_streaming_strategy": "realtime_segmenting",
        "reachability_check": false,
        "file_extract": {
            "enable": false,
            "provider": "moonshotai",
            "moonshotai_api_key": ""
        },
        "proactive_capability": {
            "add_cron_tools": true
        },
        "computer_use_runtime": "none",
        "computer_use_local_permissions": {
            "member": {
                "allow_execution": false,
                "allow_network": false,
                "filesystem_scope": "workspace"
            },
            "admin": {
                "allow_execution": true,
                "allow_network": true,
                "filesystem_scope": "host"
            }
        },
        "computer_use_require_admin": true,
        "sandbox": {
            "booter": "shipyard_neo",
            "shipyard_endpoint": "",
            "shipyard_access_token": "",
            "shipyard_ttl": 3600,
            "shipyard_max_sessions": 10,
            "shipyard_neo_endpoint": "",
            "shipyard_neo_access_token": "",
            "shipyard_neo_profile": "python-default",
            "shipyard_neo_ttl": 3600,
            "cua_image": "linux",
            "cua_os_type": "linux",
            "cua_idle_timeout": 0,
            "cua_telemetry_enabled": false,
            "cua_local": true,
            "cua_api_key": ""
        },
        "image_compress_options": {
            "max_size": 1280
        }
    },
    "agent": {
        "runtime": "astrbot",
        "config": {
            "model": {
                "provider_id": "",
                "fallback_provider_ids": [],
                "request_max_retries": 5
            },
            "persona": {
                "persona_id": "default",
                "safety_mode": true,
                "safety_mode_strategy": "system_prompt",
                "system_prompt": "",
                "tools": null,
                "skills": null
            },
            "compression": {
                "instruction": "",
                "keep_recent_ratio": 0.15,
                "provider_id": "",
                "fallback_max_tokens": 128000
            },
            "misc": {
                "max_steps": 128,
                "tool_schema_mode": "full",
                "tool_call_timeout": 120,
                "sanitize_context_by_modalities": false,
                "follow_up_mode": "steer"
            },
            "subagents": {
                "enabled": false,
                "config_ids": [],
                "max_concurrent_agents": 3,
                "task_timeout": 600
            }
        }
    },
    "provider_stt_settings": {
        "enable": false,
        "provider_id": ""
    },
    "provider_tts_settings": {
        "enable": false,
        "provider_id": "",
        "dual_output": false,
        "use_file_service": false,
        "trigger_probability": 1.0
    },
    "provider_ltm_settings": {
        "group_icl_enable": false,
        "group_message_max_cnt": 1000,
        "image_caption": false,
        "image_caption_provider_id": "",
        "image_caption_prompt": "",
        "group_message_history_enable": false,
        "group_message_history_max_cnt": 700,
        "active_reply": {
            "enable": false,
            "method": "possibility_reply",
            "possibility_reply": 0.1,
            "whitelist": []
        }
    },
    "content_safety": {
        "also_use_in_response": false,
        "internal_keywords": {"enable": true, "extra_keywords": []},
        "baidu_aip": {"enable": false, "app_id": "", "api_key": "", "secret_key": ""}
    },
    "admins_id": ["astrbot"],
    "t2i": false,
    "t2i_word_threshold": 150,
    "t2i_strategy": "remote",
    "t2i_endpoint": "",
    "t2i_use_file_service": false,
    "t2i_active_template": "base",
    "http_proxy": "",
    "no_proxy": ["localhost", "127.0.0.1", "::1", "10.*", "192.168.*"],
    "dashboard": {
        "enable": true,
        "username": "astrbot",
        "password": "",
        "pbkdf2_password": "",
        "password_storage_upgraded": false,
        "password_change_required": false,
        "onboarding_pending": false,
        "jwt_secret": "",
        "host": "0.0.0.0",
        "port": 6185,
        "disable_access_log": true,
        "trust_proxy_headers": false,
        "auth_rate_limit": {
            "enable": true,
            "average_interval": 1.0,
            "max_burst": 3
        },
        "totp": {
            "enable": false,
            "secret": "",
            "recovery_code_hash": ""
        },
        "ssl": {
            "enable": false,
            "cert_file": "",
            "key_file": "",
            "ca_certs": ""
        }
    },
    "platform": [],
    "platform_specific": {
        // 平台特异配置：按平台分类，平台下按功能分组
        "lark": {
            "pre_ack_emoji": {"enable": false, "emojis": ["Typing"]}
        },
        "telegram": {
            "pre_ack_emoji": {"enable": false, "emojis": ["✍️"]}
        },
        "discord": {
            "pre_ack_emoji": {"enable": false, "emojis": ["🤔"]}
        }
    },
    "wake_prefix": ["/"],
    "log_level": "INFO",
    "log_file_enable": false,
    "log_file_path": "logs/astrbot.log",
    "log_file_max_mb": 20,
    "temp_dir_max_size": 1024,
    "trace_enable": false,
    "trace_db_path": "logs/traces.db",
    "trace_db_max_mb": 80,
    "trace_retention_days": 7,
    "pip_install_arg": "",
    "pypi_index_url": "https://mirrors.aliyun.com/pypi/simple/",
    "persona": [], // deprecated
    "timezone": "Asia/Shanghai",
    "callback_api_base": "",
    "default_kb_collection": "", // 已过时
    "disabled_plugins": [],
    "plugin_set": ["*"],
    "kb_names": [],
    "kb_fusion_top_k": 20,
    "kb_dense_weight": 0.9,
    "kb_final_top_k": 5,
    "kb_agentic_mode": false,
    "disable_builtin_commands": false,
    "disable_metrics": false
}
```

## 字段详解

### `config_version`

配置文件版本，请勿修改。

### `platform_settings`

消息平台适配器的通用设置。

#### `platform_settings.locale`

系统语言。可选值为 `zh-CN` 和 `en-US`，默认为 `zh-CN`。用于切换核心与内置插件的系统提示、指令回复和错误提示语言，不会改变模型回答或 WebUI 界面语言。

#### `platform_settings.unique_session`

是否启用「隔离对话」。默认为 `false`。启用后，支持隔离的渠道会为每位群成员使用独立上下文；不支持隔离的渠道仍使用原有上下文。`/new` 和 `/reset` 的权限由[指令管理设置](../use/command.md)决定，默认跟随对话是否隔离。

该开关同时会改写群消息的会话标识，但**仅对支持隔离的渠道生效**（不支持隔离的渠道不改写）：`session_id` 变为平台相关的复合 ID（如 QQ 上为 `发送者ID_群ID`，钉钉上仅为 `发送者ID`），`unified_msg_origin` 也随之变化。插件如需以群为单位存储或查询数据，应使用 `event.get_group_id()` 获取原始群号，详见[处理消息事件](./star/guides/listen-message-event.md)。

#### `platform_settings.rate_limit`

当消息速率超过限制时的处理策略。`time` 为时间窗口，`count` 为消息数量，`strategy` 为限制策略。`stall` 为等待，`discard` 为丢弃。

#### `platform_settings.bot_loop_guard`

防止群聊中两个机器人无限互相回复。

- `enable`: 是否启用保护。默认为 `false`。
- `time`: 检测时间窗口，单位为秒。默认为 `120`。
- `count`: 在时间窗口内对同一发送者的回复达到多少次时触发保护。默认为 `8`。
- `cooldown`: 触发后忽略该发送者的时长，单位为秒。默认为 `300`。

`time`、`count` 和 `cooldown` 必须是正整数。任一值无效时，保护不启用，AstrBot 会在日志中输出警告。

许多平台不会标记来自机器人的消息，因此该保护按群聊会话统计 AstrBot 对每个发送者的回复次数。冷却期间，AstrBot 会丢弃该发送者在此会话中的所有消息，包括指令和交给插件处理的消息，其他成员不受影响。该保护不适用于 AstrBot 管理员和私聊。

#### `platform_settings.reply_prefix`

回复消息时的固定前缀字符串。默认为空。

#### `platform_settings.forward_threshold`

> 目前仅 QQ 平台适配器适用。

消息转发阈值。当回复内容超过一定字数后，机器人会将消息折叠成 QQ 群聊的 “转发消息”，以防止刷屏。

在 WebUI 中，选择机器人使用的配置文件，进入 `访问控制 → 白名单` 管理以下白名单设置。

#### `platform_settings.enable_id_white_list`

是否启用 ID 白名单。默认为 `true`。启用后，只有在白名单中的 ID 发来的消息才会被处理。

#### `platform_settings.id_whitelist`

ID 白名单。填写后，将只处理所填写的 ID 发来的消息事件。为空时表示不启用白名单过滤。可以使用 `/sid` 指令获取在某个平台上的会话 ID。

也可在 AstrBot 日志内获取会话 ID，当一条消息没通过白名单时，会输出 INFO 级别的日志，格式类似 `aiocqhttp:GroupMessage:547540978`

#### `platform_settings.id_blacklist`

黑名单 ID 列表。默认为空。停止处理列表中会话的消息；黑名单优先于白名单，管理员也不会豁免。

#### `platform_settings.id_whitelist_log`

是否打印未通过 ID 白名单的消息日志。默认为 `true`。

#### `platform_settings.wl_ignore_admin_on_group` & `platform_settings.wl_ignore_admin_on_friend`

- `wl_ignore_admin_on_group`: 是否管理员发送的群组消息无视 ID 白名单。默认为 `true`。

- `wl_ignore_admin_on_friend`: 是否管理员发送的私聊消息无视 ID 白名单。默认为 `true`。

#### `platform_settings.reply_with_mention`

是否在回复消息时 @ 提到用户。默认为 `false`。

#### `platform_settings.reply_with_quote`

是否在回复消息时引用用户的消息。默认为 `false`。

#### `platform_settings.path_mapping`

*该配置项已经在 v4.0.0 版本之后被废弃。*

路径映射列表。用于将消息中的文件路径进行替换。每个映射项包含 `from` 和 `to` 两个字段，表示将消息中的 `from` 路径替换为 `to` 路径。

#### `platform_settings.segmented_reply`

分段回复设置。

- `enable`: 是否启用分段回复。默认为 `false`。
- `only_llm_result`: 是否仅对 LLM 生成的回复进行分段。默认为 `true`。
- `interval_method`: 分段间隔方法。可选值为 `random` 和 `log`。默认为 `random`。
- `interval`: 分段间隔时间，仅在 `interval_method` 为 `random` 时适用。填写两个逗号分隔的数字，表示最小和最大间隔时间（单位：秒）。默认为 `"1.5,3.5"`。
- `log_base`: 对数基底，仅在 `interval_method` 为 `log` 时适用。默认为 `2.6`。
- `words_count_threshold`: 分段回复的字数上限。只有字数小于此值的消息才会被分段，超过此值的长消息将直接发送（不分段）。默认为 `150`。
- `split_mode`: 分段模式。可选值为 `regex`（正则表达式）和 `words`（分段词列表）。默认为 `regex`。
- `regex`: 用于分段的正则表达式。默认按成对引号和括号外的中文句号分段，保留引号和括号内的标点。
- `split_words`: 分段词列表，当 `split_mode` 为 `words` 时适用，检测到列表中的任意词即分段。默认为 `["。", "？", "！", "~", "…"]`。
- `content_cleanup_rule`: 用于清理每段内容的正则表达式。默认移除每段末尾的中英文句号，更符合常见的中文群聊风格。比如`我到了。你慢慢来。`会分成`我到了`和`你慢慢来`两条消息。

#### `platform_settings.no_permission_reply`

是否在用户没有权限时回复无权限的提示消息。默认为 `true`。

#### `platform_settings.empty_mention_waiting`

是否启用空 @ 等待机制。默认为 `true`。启用后，当用户发送一条仅包含 @ 机器人的消息时，机器人会等待用户在 60 秒内发送下一条消息，并将两条消息合并后进行处理。这在某些平台不支持 @ 和语音/图片等消息同时发送时特别有用。

#### `platform_settings.empty_mention_waiting_need_reply`

在上面一个配置项(`empty_mention_waiting`)中，如果启用了触发等待，启用此项后，机器人会立即使用 LLM 生成一条回复。否则，将不回复而只是等待。默认为 `true`。

#### `platform_settings.friend_message_needs_wake_prefix`

是否在消息平台的私聊消息中需要唤醒前缀。默认为 `false`。启用后，在私聊消息中，用户需要使用唤醒前缀才能触发机器人的响应。

#### `platform_settings.ignore_bot_self_message`

是否忽略机器人自己发送的消息。默认为 `false`。启用后，机器人将不会处理自己发送的消息，在某些平台可以防止死循环。

#### `platform_settings.ignore_at_all`

是否忽略 @ 全体成员的消息。默认为 `false`。启用后，机器人将不会响应包含 @ 全体成员的消息。

### `provider_sources`

> 此配置项仅在 `data/cmd_config.json` 中生效，AstrBot 不会读取 `data/config/` 目录下的配置文件中的此项。

已配置的模型提供商连接源列表（保存 API Base URL、API Key、提供商类型等连接信息）。聊天类连接源支持高级选项 `streaming_request`（布尔值，默认 `true`），用于控制 AstrBot 向上游模型发起请求时是否使用流式接口，与回复给平台的 `streaming_response` 相互独立；对于不支持流式或 SSE 工具调用异常的中转，可将该项设为 `false` 回退到非流式请求。对于启用了 `gm_resp_image_modal` 的 Gemini 连接源，上游请求会自动使用非流式模式。

### `provider`

> 此配置项仅在 `data/cmd_config.json` 中生效，AstrBot 不会读取 `data/config/` 目录下的配置文件中的此项。

已配置的模型实例列表，关联自 `provider_sources`。

### `provider_settings`

大语言模型与内置 AI 能力的通用设置。

#### `provider_settings.enable`

是否启用大语言模型聊天。默认为 `true`。

#### `provider_settings.default_image_caption_provider_id`

默认的图像描述模型提供商 ID。必须是 `provider` 列表中已配置的提供商 ID。如果为空，则代表不使用图像描述功能。

此配置项的意思是，当用户发送一张图片时，AstrBot 会使用此提供商来生成对图片的描述文本，并将描述文本作为对话的上下文之一。这在对话模型不支持多模态输入时特别有用。

#### `provider_settings.image_caption_prompt`

图像描述的提示词模板。默认为 `"Please describe the image using Chinese."`。

#### `provider_settings.provider_pool`

*此配置项尚未实际使用*

#### `provider_settings.wake_prefix`

使用 LLM 聊天额外的触发条件。如填写 `chat`，则需要发送消息时要以 `/chat` 才能触发 LLM 聊天。其中 `/` 是机器人的唤醒前缀。是一个防止滥用的手段。

#### `provider_settings.web_search`

是否启用 AstrBot 自带的网页搜索能力。默认为 `false`。启用后，LLM 可能会自动搜索网页并根据内容回答。

#### `provider_settings.websearch_provider`

网页搜索提供商类型。默认为 `tavily`。目前支持 `serpapi`、`deepseek`、`tavily`、`bocha`、`baidu_ai_search`、`brave`、`firecrawl`、`exa`、`anysearch`。

- `serpapi`：使用 SerpApi Google Search、Google News、Google Images Light、Google Finance 和 Google Scholar。
- `deepseek`：使用 DeepSeek Search API。
- `tavily`：使用 Tavily 搜索引擎。
- `bocha`：使用 BoCha 搜索引擎。
- `baidu_ai_search`：使用百度 AI Search（MCP）。
- `brave`：使用 Brave Search API。
- `firecrawl`：使用 Firecrawl Search API。
- `exa`：使用 Exa Search API。
- `anysearch`：使用 AnySearch API。

#### `provider_settings.websearch_tavily_key`

Tavily 搜索引擎的 API Key 列表。使用 `tavily` 作为网页搜索提供商时需要填写。

#### `provider_settings.websearch_bocha_key`

BoCha 搜索引擎的 API Key 列表。使用 `bocha` 作为网页搜索提供商时需要填写。

#### `provider_settings.websearch_brave_key`

Brave 搜索引擎的 API Key 列表。使用 `brave` 作为网页搜索提供商时需要填写。

#### `provider_settings.websearch_firecrawl_key`

Firecrawl 搜索引擎的 API Key 列表。使用 `firecrawl` 作为网页搜索提供商时需要填写。

#### `provider_settings.websearch_baidu_app_builder_key`

百度千帆智能云 AppBuilder API Key（单字符串）。使用 `baidu_ai_search` 时填写。

#### `provider_settings.websearch_exa_key`

Exa 搜索引擎的 API Key 列表。使用 `exa` 时填写。

#### `provider_settings.websearch_anysearch_key`

AnySearch API Key 列表。使用 `anysearch` 时可填写，留空则走每日免费限额的匿名模式。

#### `provider_settings.websearch_deepseek_key`

DeepSeek 搜索引擎的 API Key 列表。使用 `deepseek` 作为网页搜索提供商时需要填写。可使用与对话模型相同的 API Key，配置相互独立。同账号下的多个 Key 共享 QPS 限制。

#### `provider_settings.websearch_serpapi_key`

SerpApi Google Search、Google News、Google Images Light、Google Finance 和 Google Scholar 共用的 API Key 列表。使用 `serpapi` 作为网页搜索提供商时需要填写。前往 [SerpApi](https://serpapi.com/manage-api-key) 获取 Key。多个 Key 轮询使用，鉴权或额度错误时会尝试下一个 Key。

#### `provider_settings.web_search_link`

是否在回复中提示模型附上搜索结果的链接。默认为 `false`。

#### `provider_settings.display_reasoning_text`

是否在回复中显示模型的推理过程。默认为 `false`。

#### `provider_settings.identifier`

是否在 Prompt 前加上群成员的名字以让模型更好地了解群聊状态。默认为 `false`。启用将略微增加 token 开销。

#### `provider_settings.group_name_display`

是否在提示模型了解所在群的名称。默认为 `false`。此配置项目前仅在 QQ 平台适配器中生效。

#### `provider_settings.datetime_system_prompt`

是否在系统提示词中加上当前机器的日期时间。默认为 `true`。

#### `provider_settings.persona_pool`

*此配置项尚未实际使用*

#### `provider_settings.prompt_prefix`

用户提示词。可使用 `{{prompt}}` 作为用户输入的占位符。如果不输入占位符则代表添加在用户输入的前面。

#### `provider_settings.streaming_response`

是否启用流式响应输出。默认为 `false`。该选项仅控制 AstrBot 向平台交付回复的方式，与上游请求的 `provider_sources.streaming_request` 相互独立。启用后，回复的显示方式取决于平台适配器。例如，WebChat 可以逐步显示回复，钉钉则会收齐内容后一次发送。

#### `provider_settings.show_tool_use_status`

是否显示工具使用状态。默认为 `false`。启用后，模型在使用工具时会显示工具的名称和输入参数。

#### `provider_settings.show_tool_call_result`

是否输出工具调用结果。默认为 `false`。仅在启用 `show_tool_use_status` 时生效，最多展示 70 个字符。

#### `provider_settings.buffer_intermediate_messages`

是否合并 Agent 中间消息。默认为 `false`。开启后，非流式模式下多步工具调用过程中产生的中间文本将缓冲，待 Agent 完成后合并为一条回复发送。

#### `provider_settings.max_quoted_fallback_images`

转发消息中图片获取上限。默认为 `20`，超出部分会被截断。

#### `provider_settings.quoted_message_parser`

引用及合并转发消息解析限制：

- `max_component_chain_depth`: 嵌套消息链最大解析深度，默认为 `4`。
- `max_forward_node_depth`: 合并转发节点最大递归深度，默认为 `6`。
- `max_forward_fetch`: 单次最多获取的合并转发节点数，默认为 `32`。
- `warn_on_action_failure`: 解析转发消息失败时是否提示警告，默认为 `false`。

#### `provider_settings.unsupported_streaming_strategy`

在不支持流式回复的平台上的处理策略（替代旧版的 `streaming_segmented`）。默认为 `"realtime_segmenting"`（实时分段回复）。

#### `provider_settings.reachability_check`

`/provider` 命令列出模型时是否并发检测连通性。默认为 `false`。开启后会主动调用模型测试，可能产生额外 token 消耗。

#### `provider_settings.file_extract`

文档解析能力配置（`enable` 默认为 `false`，`provider` 默认 `"moonshotai"`，`moonshotai_api_key`）。

#### `provider_settings.proactive_capability`

主动型能力配置（`add_cron_tools` 默认为 `true`，控制是否向 Agent 注入定时任务工具）。

#### `provider_settings.computer_use_runtime` / `computer_use_local_permissions` / `computer_use_require_admin` / `sandbox`

Agent 电脑使用与沙箱运行配置：

- `computer_use_runtime`: 可选 `none`（默认）、`local`（本机环境）、`sandbox`（第三方沙箱环境）。
- `computer_use_local_permissions`: 按 `member` 和 `admin` 分别配置本机 `allow_execution`、`allow_network` 和 `filesystem_scope`（`none` / `workspace` / `host`）。
- `computer_use_require_admin`: 使用远程沙箱能力是否需要 AstrBot 管理员权限，默认为 `true`。
- `sandbox`: 第三方沙箱驱动设置，`booter` 默认为 `"shipyard_neo"`（还支持 `"shipyard"`、`"cua"`），并包含各驱动的端点、凭证、TTL 等配置。详见 [Agent 沙盒环境](../use/astrbot-agent-sandbox.md)。

#### `provider_settings.image_compress_options`

模型输入图片配置，`max_size` 默认为 `1280`（像素，长边上限，同时保证单张图片严格小于 512 KiB）。详见 [模型输入图片处理](../providers/image-formats.md)。

> 原 `provider_settings` 下的 `default_provider_id`、`default_personality`、`max_agent_step` 和 `tool_call_timeout` 已迁移至下方的 `agent.config`；`max_context_length` 和 `dequeue_context_length` 已随按轮数截断策略一同移除；`streaming_segmented` 已由 `unsupported_streaming_strategy` 替代。

### `agent`

Agent 执行方式与运行时配置（旧版配置会在加载时自动迁移至此结构）：

- `agent.runtime`: 当前配置文件使用的 Agent 执行器，默认为 `"astrbot"`（内置 Agent 执行器），也支持 `"dify"`、`"coze"`、`"dashscope"`、`"deerflow"`。
- `agent.config`: 对应执行器的运行配置。当 `runtime` 为 `"astrbot"` 时包含：
  - `model`: `provider_id`（主对话模型 ID）、`fallback_provider_ids`（回退模型列表）、`request_max_retries`（请求最大重试次数，默认 `5`）。
  - `persona`: `persona_id`（默认人格 ID，默认 `"default"`）、`safety_mode`（健康模式，默认 `true`）、`safety_mode_strategy`（默认 `"system_prompt"`）、`system_prompt`、`tools`、`skills`。
  - `compression`: 上下文压缩配置，`instruction`、`keep_recent_ratio`（默认 `0.15`）、`provider_id`、`fallback_max_tokens`（默认 `128000`）。
  - `misc`: `max_steps`（最大步数，默认 `128`）、`tool_schema_mode`（默认 `"full"`）、`tool_call_timeout`（工具调用超时秒数，默认 `120`）、`sanitize_context_by_modalities`（默认 `false`）、`follow_up_mode`（生成中收到消息的处理方式，默认 `"steer"`，可选 `"queue"`）。
  - `subagents`: 子代理配置，`enabled`（默认 `false`）、`config_ids`（专用 Agent 配置 ID 列表）、`max_concurrent_agents`（单会话并发上限，默认 `3`）、`task_timeout`（超时秒数，默认 `600`）。

#### `provider_stt_settings`

语音转文本服务提供商的通用设置。

#### `provider_stt_settings.enable`

是否启用语音转文本服务。默认为 `false`。

#### `provider_stt_settings.provider_id`

语音转文本服务提供商 ID。必须是 `provider` 列表中已配置的 STT 提供商 ID。

#### `provider_tts_settings`

文本转语音服务提供商的通用设置。

#### `provider_tts_settings.enable`

是否启用文本转语音服务。默认为 `false`。

#### `provider_tts_settings.provider_id`

文本转语音服务提供商 ID。必须是 `provider` 列表中已配置的 TTS 提供商 ID。

#### `provider_tts_settings.dual_output`

是否启用双输出。默认为 `false`。启用后，机器人会同时发送文本和语音消息。

#### `provider_tts_settings.use_file_service`

是否启用文件服务。默认为 `false`。启用后，机器人会将输出的语音文件以 HTTP 文件外链的形式提供给消息平台。此配置项依赖于 `callback_api_base` 的配置。

#### `provider_tts_settings.trigger_probability`

TTS 触发概率。默认为 `1.0`（始终触发），可设为 `0.0` 到 `1.0` 之间的浮点数按概率触发语音回复。

#### `provider_ltm_settings`

群聊上下文感知服务提供商的通用设置。

#### `provider_ltm_settings.group_icl_enable`

是否将群聊记录注入模型上下文。默认为 `false`。启用后，机器人会暂存群聊中的对话内容，并在下一次回复时注入模型上下文。

上下文的内容会被放在对话的系统提示词中。

#### `provider_ltm_settings.group_message_max_cnt`

注入上下文所保留的最大群聊消息数量。默认为 `1000`。超过此数量的消息将被丢弃。仅在群聊记录注入上下文开启时生效。

#### `provider_ltm_settings.image_caption`

是否自动使用群聊图片转述模型生成图片描述并注入上下文。默认为 `false`。仅在群聊记录注入上下文开启时生效。请谨慎使用，因为这可能会增加大量的 API 调用和 token 开销。

#### `provider_ltm_settings.image_caption_provider_id`

群聊图片转述模型 ID。用于群聊记录注入上下文的图片理解，与全局图片转述模型分开配置。

#### `provider_ltm_settings.image_caption_prompt`

群聊图片转述模型使用的提示词。默认为空。留空时，WebUI 显示 `provider_settings.image_caption_prompt` 的当前值，模型使用该提示词描述群聊记录中的图片。

#### `provider_ltm_settings.group_message_history_enable`

是否将群内消息持久化保存，并允许模型通过工具查询群内历史消息。默认为 `false`。

#### `provider_ltm_settings.group_message_history_max_cnt`

持久化保存的最大群聊消息数量，默认为 `700`。超过后抛弃旧的消息。

#### `provider_ltm_settings.active_reply`

- `enable`: 是否启用主动回复。默认为 `false`。
- `method`: 主动回复的方法。可选值为 `possibility_reply`。
- `possibility_reply`: 主动回复的概率。默认为 `0.1`。仅在 `method` 为 `possibility_reply` 时适用。
- `whitelist`: 主动回复的 ID 白名单。仅在此列表中的 ID 才会触发主动回复。为空时表示不启用白名单过滤。可以使用 `/sid` 指令获取在某个平台上的会话 ID。

### `content_safety`

内容安全设置。

#### `content_safety.also_use_in_response`

是否在 LLM 回复中也进行内容安全检查。默认为 `false`。启用后，机器人生成的回复也会经过内容安全检查，以防止生成不当内容。

#### `content_safety.internal_keywords`

内部关键词检测设置。

- `enable`: 是否启用内部关键词检测。默认为 `true`。
- `extra_keywords`: 额外的关键词列表，支持正则表达式。默认为空。

#### `content_safety.baidu_aip`

百度 AI 内容审核设置。

- `enable`: 是否启用百度 AI 内容审核。默认为 `false`。
- `app_id`: 百度 AI 内容审核的 App ID。
- `api_key`: 百度 AI 内容审核的 API Key。
- `secret_key`: 百度 AI 内容审核的 Secret Key。

> [!TIP]
> 如果要启用百度 AI 内容审核，请先 `pip install baidu-aip`。

### `admins_id`

管理员 ID 列表。如果安装了 `builtin_commands_extension` 插件，也可以使用 `/op`、`/deop` 指令添加或删除管理员。

在 WebUI 的 `配置文件` 中选择机器人使用的配置文件，再进入 `访问控制 → 管理员 → 管理员 ID` 设置。给机器人发送 `/sid` 指令以获取 `UID`。

### `t2i`

是否启用文本转图像功能。默认为 `false`。启用后，当用户发送的消息超过一定字数时，机器人会将消息渲染成图片发送给用户，以提高可读性并防止刷屏。支持 Markdown 渲染。

### `t2i_word_threshold`

文本转图像的字数阈值。默认为 `150`。当用户发送的消息超过此字数时，机器人会将消息渲染成图片发送给用户。

### `t2i_strategy`

文本转图像的渲染策略。可选值为 `local` 和 `remote`。默认为 `remote`。

- `local`: 使用 AstrBot 本地的文本转图像服务进行渲染。效果较差，但不依赖外部服务。
- `remote`: 使用远程的文本转图像服务进行渲染。默认使用 AstrBot 官方提供的服务，效果较好。

### `t2i_endpoint`

AstrBot API 的地址。用于渲染 Markdown 图片。当 `t2i_strategy` 为 `remote` 时生效。默认为空，表示使用 AstrBot 官方提供的服务。

### `t2i_use_file_service`

是否启用文件服务。默认为 `false`。启用后，机器人会将渲染的图片以 HTTP 文件外链的形式提供给消息平台。此配置项依赖于 `callback_api_base` 的配置。

### `http_proxy`

HTTP 代理。如 `http://localhost:7890`。Docker 部署时请填写 AstrBot 容器能访问到的地址，见 [Docker 部署](../deploy/astrbot/docker.md)。

### `no_proxy`

不使用代理的地址列表。默认为 `["localhost", "127.0.0.1", "::1", "10.*", "192.168.*"]`。

### `dashboard`

AstrBot WebUI 配置。

请不要随意修改 `password`、`pbkdf2_password` 或 `jwt_secret`。默认情况下，需先用初始密码[登录 WebUI](../use/webui.md#登录与首次引导)，再设置管理员账号和新密码。如忘记密码，可使用 `astrbot password` 或 `python main.py --reset-password` 重置。

- `enable`: 是否启用 AstrBot WebUI。默认为 `true`。
- `username`: AstrBot WebUI 用户名。
- `password`: 旧版密码字段（默认空字符串，保留用于兼容迁移）。
- `pbkdf2_password`: PBKDF2 编码后的 WebUI 密码哈希。
- `password_storage_upgraded` / `password_change_required` / `onboarding_pending`: 密码存储迁移、强制改密与首次使用引导状态标记。
- `jwt_secret`: JWT 密钥。AstrBot 会在初始化时随机生成，请勿随意修改。
- `host`: AstrBot WebUI 监听地址。默认为 `0.0.0.0`。
- `port`: AstrBot WebUI 监听端口。默认为 `6185`。
- `disable_access_log`: 是否关闭 HTTP 访问日志。默认为 `true`。
- `trust_proxy_headers`: 是否信任 `X-Forwarded-For` / `X-Real-IP` 等代理请求头获取客户端 IP。默认为 `false`。
- `auth_rate_limit`: 登录接口限流设置（`enable`、`average_interval`、`max_burst`）。
- `totp`: 二步验证（TOTP）配置（`enable`、`secret`、`recovery_code_hash`）。
- `ssl`: HTTPS/TLS 证书配置（`enable`、`cert_file`、`key_file`、`ca_certs`）。

### `platform`

> 此配置项仅在 `data/cmd_config.json` 中生效，AstrBot 不会读取 `data/config/` 目录下的配置文件中的此项。

已配置的 AstrBot 消息平台适配器的配置列表。

### `platform_specific`

平台特异配置。按平台分类，平台下按功能分组。

#### `platform_specific.<platform>.pre_ack_emoji`

启用后，当请求 LLM 前，AstrBot 会先发送一个预回复的表情以告知用户正在处理请求。此功能目前在飞书、Telegram 和 Discord 平台适配器中生效。

##### lark (飞书)

- `enable`: 是否启用飞书消息预回复表情。默认为 `false`。
- `emojis`: 预回复的表情列表。默认为 `["Typing"]`。表情枚举名参考：[表情文案说明](https://open.feishu.cn/document/server-docs/im-v1/message-reaction/emojis-introduce)

##### telegram

- `enable`: 是否启用 Telegram 消息预回复表情。默认为 `false`。
- `emojis`: 预回复的表情列表。默认为 `["✍️"]`。Telegram 仅支持固定反应集合，参考：[reactions.txt](https://gist.github.com/Soulter/3f22c8e5f9c7e152e967e8bc28c97fc9)

##### discord

- `enable`: 是否启用 Discord 消息预回复表情。默认为 `false`。
- `emojis`: 预回复的表情列表。默认为 `["🤔"]`。Discord反应支持参考：[Discord Reaction FAQ](https://support.discord.com/hc/en-us/articles/12102061808663-Reactions-and-Super-Reactions-FAQ)

### `wake_prefix`

唤醒前缀。默认为 `/`。当消息以 `/` 开头时，AstrBot 会被唤醒。

> [!TIP]
> 如果唤醒的会话不在 ID 白名单中，AstrBot 将不会响应。

### `log_level`

日志级别。默认为 `INFO`。可以设置为 `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`。

### `log_file_enable` / `log_file_path` / `log_file_max_mb`

文件日志设置：`log_file_enable`（默认 `false`）开启后在控制台输出的同时写入文件；`log_file_path` 默认 `"logs/astrbot.log"`（相对 `data` 目录）；`log_file_max_mb` 默认 `20` MB，超限自动轮转。

### `temp_dir_max_size`

`data/temp` 临时目录容量上限（MB），默认为 `1024`。系统每 10 分钟检查一次，超限时按修改时间从旧到新清理，释放约 30% 当前占用空间。

### `trace_enable`

是否启用追踪记录。默认为 `false`。可在 `设置 → 常规 → 日志 → 启用追踪记录` 中切换，与追踪页的启动/暂停按钮共用同一配置。启用后，AstrBot 会记录运行追踪信息，可以在管理面板的 `数据与日志 → 追踪` 页面查看。

开启后自动持久化；暂停不删除历史，已开始的追踪仍会记录完成状态。OpenTelemetry API 和 SDK 负责 Span ID、父子关系、起止时间、状态、事件和活动上下文。日志会关联当前活动的 `trace_id` / `span_id`，插件仍使用原来的 `astrbot.api.logger`。AstrBot 使用独立的 TracerProvider，不替换全局 Provider，不添加导出器或自动埋点。SQLite 持久化、JSON API/SSE 和现有历史数据格式保持不变，不启用 OTLP 导出。标准环境变量 `OTEL_SDK_DISABLED=true` 也会关闭 SDK 追踪。

框架入口组合使用 `log_context(...)`、`event_context(event)` 和独立的 `trace_execution(event.trace)`。只有最外层追踪执行作用域在消息处理、发送及历史保存结束后完成追踪；异常或取消会标记错误并原样抛出。`event_context(event)` 仅负责绑定当前事件、注册活动事件及清理临时文件；`TraceSpan.context()` 仅绑定根 Span，不负责结束追踪。插件无需在处理器中调用这些由框架入口管理的执行作用域。

### `trace_db_path`

独立 SQLite 路径，默认 `logs/traces.db`（相对 `data` 目录），更改路径后重启生效。数据库、WAL 和 SHM 不受“清理日志”影响。追踪正文可能包含消息、插件参数和工具结果，请限制数据库文件访问权限。

### `trace_db_max_mb` / `trace_retention_days`

正整数，默认容量目标 80 MB、保留 7 天，不支持无限容量。达到容量或过期后按完整 trace 淘汰旧数据；WAL、检查点和回收页面可能暂时增加磁盘占用，因此容量不是瞬时硬上限。单条追踪也有内容、Span 和事件数量限制，截断会在详情中提示。

旧配置在加载时自动迁移，新配置优先，旧 JSONL 文件保留但不再写入或自动导入：

| 旧配置 | 新配置/行为 |
| --- | --- |
| `trace_enable` | 保持不变，控制新追踪记录与持久化 |
| `trace_log_enable` | 移除，不再单独开关 JSONL |
| `trace_log_path` | 移除，默认改用 `trace_db_path: logs/traces.db` |
| `trace_log_max_mb` | 未指定新容量时，正整数乘 4 迁移为 `trace_db_max_mb`（接近原当前文件加 3 份备份预算）；无效值改用 80 MB |

新增 `trace_retention_days` 默认为 7 天。

### `pip_install_arg`

`pip install` 的参数。如 `-i https://mirrors.tuna.tsinghua.edu.cn/pypi/web/simple`。

### `pypi_index_url`

PyPI 镜像源地址。默认为 `https://mirrors.aliyun.com/pypi/simple/`。

### `persona`

*此配置项已经在 v4.0.0 版本之后被废弃。请使用 WebUI 来配置人格。*

已配置的人格列表。每个人格包含 `id`, `name`, `description`, `system_prompt` 四个字段。

### `timezone`

时区设置。请填写 IANA 时区名称, 如 Asia/Shanghai, 为空时使用系统默认时区。所有时区请查看: [IANA Time Zone Database](https://data.iana.org/time-zones/tzdb-2021a/zone1970.tab)。

### `callback_api_base`

AstrBot API 的基础地址。用于文件服务和插件回调等功能。如 `http://example.com:6185`。默认为空，表示不启用文件服务和插件回调功能。

### `default_kb_collection`

*此配置项已过时，请使用下方的 `kb_names` 列表。* 默认知识库名称，为空表示不使用知识库。

### `disabled_plugins`

按配置文件/会话级别排除的非保留插件列表，用于屏蔽对应会话的处理器、工具与技能，不会阻止插件在启动时加载。空列表表示不额外排除。

### `plugin_set`

已启用的插件列表。`*` 表示启用所有可用的插件。默认为 `["*"]`。

### `kb_names` / `kb_fusion_top_k` / `kb_dense_weight` / `kb_final_top_k` / `kb_agentic_mode`

- `kb_names` 指定关联的知识库名称列表（默认 `[]`）。
- `kb_fusion_top_k` 控制融合检索阶段的结果数（默认 `20`），`kb_final_top_k` 控制最终返回的结果数（默认 `5`）。
- `kb_dense_weight` 设置稠密检索的权重，范围为 `0` 到 `1`，默认 `0.9`。稀疏检索的权重为 `1 - kb_dense_weight`。
- `kb_agentic_mode` 控制是否启用 Agentic 知识库检索（默认 `false`）。

### `disable_builtin_commands`

是否禁用 AstrBot 核心自带指令（如 `/help`、`/sid`、`/new` 等）。默认为 `false`。

### `disable_metrics`

是否禁用用户体验改进计划。默认为 `false`。开启后不再上传匿名使用统计数据；也可通过环境变量 `ASTRBOT_DISABLE_METRICS=1` 关闭。
