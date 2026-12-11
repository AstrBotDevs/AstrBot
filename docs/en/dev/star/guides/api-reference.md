---
outline: [2, 3]
---

# Plugin API & Version Reference

> Compiled from AstrBot `v4.30.4` source code and changelogs, this reference summarizes signatures, descriptions, and introduced versions across all 11 `astrbot.api.*` public modules, decorators and filters, core classes and attributes, message components, provider and decision services, programmatic Agent runtime types, built-in managers, plugin services, plugin Web APIs, and platform adapter interfaces.

## 1. Core Plugin Capabilities by Version

The table below lists when major plugin capabilities were introduced, making it easy to look up compatibility and declare `astrbot_version` in `metadata.yaml` (PEP 440 format **without** a leading `v`, e.g. `>=4.30.0`):

| Introduced | Core Plugin Capabilities |
| --- | --- |
| `3.4.0` | `@filter.command` / `command_group` / `regex` / `event_message_type` / `platform_adapter_type` / `permission_type`, `@filter.on_llm_request` / `on_decorating_result` / `after_message_sent` |
| `3.4.15` | `_conf_schema.json` plugin configuration system (`AstrBotConfig`) |
| `3.4.35` | `Star.terminate()`, `@filter.on_astrbot_loaded()` |
| `3.4.36` | `@session_waiter` / `SessionController` multi-turn session control |
| `3.5.3` | `StarTools.get_data_dir()`, `event.send_streaming()` |
| `3.5.12` | `context.register_web_api()` dynamic plugin HTTP routes |
| `3.5.20` | Automatic plugin registration via `Star` subclassing (`@register` no longer required) |
| `4.0.0` | `context.get_platform_inst()`, `context.get_config(umo)`, `context.persona_manager`, config `_special` / `condition` |
| `4.5.7` | `context.llm_generate()`, `context.tool_loop_agent()`, `context.get_current_chat_provider_id()`, `@filter.llm_tool` `array[T]` |
| `4.9.2` | Built-in `Star` KV storage (`put_kv_data` / `get_kv_data` / `delete_kv_data`), `self.name`, config `slider` |
| `4.10.4` | Config type `template_list` |
| `4.11.0` | `@filter.on_waiting_llm_request()` |
| `4.12.2` | `@filter.on_using_llm_tool()`, `@filter.on_llm_tool_respond()` |
| `4.13.0` | Config type `file` (file uploads) |
| `4.14.0` | `context.cron_manager` scheduled / future jobs |
| `4.17.5` | `@filter.on_plugin_error()` error interception hook |
| `4.17.6` | `metadata.yaml` `astrbot_version` and `support_platforms` validation |
| `4.18.2` | `@filter.on_plugin_loaded()`, `@filter.on_plugin_unloaded()` |
| `4.23.2` | `@filter.on_agent_begin()`, `@filter.on_agent_done()` |
| `4.24.2` | Bundled plugin `skills/`, `.astrbot-plugin/i18n/`, `short_desc`, standalone `plugin_page`, `TextPart.mark_as_temp()` |
| `4.26.0` | `astrbot.api.web` (FastAPI request proxy & response helpers), `Platform.create_event()` adapter hook |
| `4.26.8` | Per-plugin `self.logger` / `astrbot.api.logger` routing and log levels, config type `dict` (`DEFAULT_VALUE_MAP`; user-added key preservation since `4.28.0`) |
| `4.27.3` | Async provider getters & tool activation (`get_using_*_provider_async`, `activate_llm_tool_async`) |
| `4.28.0` | Masked config secret fields (`secret`) |
| `4.28.1` | `PermissionType.GROUP_ADMIN` / `SHARED_GROUP_ADMIN`, `event.untrack_temporary_local_file()` |
| `4.29.4` | Cross-platform buttons `ActionRow` / `Button` + `@filter.button_action()`, `context.decision` |
| `4.30.0` | Requires Python `>=3.12`; consolidated public imports (`astrbot.api.{agents,util,interactive_ui}`), `context.agent.run_turn()`, `await context.get_locale()`, `context.conversations` event sourcing, ChatUI interactive views & workbenches (`views` / `event.view_result()` / `@filter.ui_action()`), unified MCP tool naming `mcp__<server>__<tool>`, `metadata.yaml` `category` / `contributors` / `links` |
| `4.30.4` | Typed cross-plugin services (`context.service`, `@service_contract`, `@requires_services`, `ServiceRequirement`, `ServiceUnavailableError`), versioned `metadata.yaml` `dependencies`, `context.reload_star()`, `context.get_all_rerank_providers()`, `ViewSpec.icon` custom sidebar icons, config `_special` `select_provider_{embedding,rerank,decision}` |

## 2. Deprecated APIs & Replacements

| Deprecated API | Recommended Replacement | Notes |
| --- | --- | --- |
| `Star.__del__` | `async def terminate(self)` | Legacy destructor cleanup hook (deprecated) |
| `Context.activate_llm_tool` | `await context.activate_llm_tool_async(name)` | Sync tool activation (deprecated) |
| `Context.deactivate_llm_tool` | `await context.deactivate_llm_tool_async(name)` | Sync tool deactivation (deprecated) |
| `Context.get_using_provider` | `await context.get_using_provider_async(umo)` | Sync active chat provider getter (deprecated) |
| `Context.get_using_tts_provider` | `await context.get_using_tts_provider_async(umo)` | Sync active TTS provider getter (deprecated) |
| `Context.get_using_stt_provider` | `await context.get_using_stt_provider_async(umo)` | Sync active STT provider getter (deprecated) |
| `Context.get_platform` | `context.get_platform_inst(platform_id)` | Lookup adapter by platform type (deprecated since `4.0.0`) |
| `Context.register_llm_tool` | `@filter.llm_tool()` or `context.add_llm_tools()` | Functional LLM tool registration (deprecated) |
| `Context.unregister_llm_tool` | `await context.deactivate_llm_tool_async(name)` | LLM tool removal (deprecated) |
| `Context.register_commands` | `@filter.command()` | Functional command registration (deprecated since `3.4.0`) |
| `Context.register_task` | `asyncio.create_task()` inside `Star.initialize()` | Background task helper (deprecated) |
| `StarTools.activate_llm_tool` | `await StarTools.activate_llm_tool_async(name)` | Sync tool activation (deprecated) |
| `StarTools.deactivate_llm_tool` | `await StarTools.deactivate_llm_tool_async(name)` | Sync tool deactivation (deprecated) |
| `StarTools.register_llm_tool` | `@filter.llm_tool()` or `context.add_llm_tools()` | Delegates to deprecated `context.register_llm_tool` |
| `StarTools.unregister_llm_tool` | `await StarTools.deactivate_llm_tool_async(name)` | Delegates to deprecated `context.unregister_llm_tool` |
| `ConversationManager.update_conversation_title` | `await context.conversations.update_conversation(..., title=...)` | Update conversation title (deprecated) |
| `ConversationManager.update_conversation_persona_id` | `await context.conversations.update_conversation(..., persona_id=...)` | Update conversation persona (deprecated) |
| `AstrMessageEvent.request_llm` | `context.llm_generate()` / `tool_loop_agent()` / `context.agent.run_turn()` | Legacy event-level `ProviderRequest` builder (deprecated since `4.14.1`) |
| `MessageChain.error` | `MessageChain.message()` | Append error text (deprecated) |
| `astrbot.api.star.register` | Subclass `Star` with `metadata.yaml` | Legacy class registration decorator (deprecated since `3.5.20`) |
| `astrbot.api.event.CommandResult` | `MessageEventResult` | Legacy alias for `MessageEventResult` |
| `astrbot.api.sp` | `self.put_kv_data()` / `get_kv_data()` / `delete_kv_data()` | Global `SharedPreferences` without plugin isolation; use `Star` KV storage for plugin-private state |
| `astrbot.api.html_renderer` | `self.context.html_renderer` / `self.html_render()` / `self.text_to_image()` | Global renderer singleton (deprecated in source) |
| `from astrbot.api.all import *` | Explicit imports from `astrbot.api.{star,event,agents,provider,platform,web,interactive_ui,util,message_components}` | `astrbot.api.all` lags behind submodules and bypasses per-plugin logger routing |
| `load_config` / `put_config` / `update_config` | `_conf_schema.json` + `AstrBotConfig` | Legacy file config helpers (`astrbot/core/star/config.py`) |

## 3. Public Import Module Map (All 11 `astrbot.api.*` Modules)

> Always import from `astrbot.api.*` rather than internal `astrbot.core.*` paths. Every exported symbol is documented in detail in the referenced section below.

| Module | Introduced | Purpose | Detailed Reference |
| --- | --- | --- | --- |
| `astrbot.api` | `<=3.4.0` | Top-level entry: per-plugin logger, config class, tool types, and decorators | See "Top-Level `astrbot.api` Exports" below |
| `astrbot.api.star` | `<=3.4.0` | Plugin base class `Star`, `Context`, `StarTools`, and typed plugin service contracts (`service_contract`, `requires_services`, `ServiceRequirement`, `ServiceUnavailableError` since `4.30.4`, plus deprecated `register`; 8 exports) | Section 6 / Section 10 |
| `astrbot.api.event` | `<=3.4.0` | `AstrMessageEvent`, `MessageChain`, `MessageEventResult`, `EventResultType`, `ResultContentType`, `CommandResult` | Section 6 |
| `astrbot.api.event.filter` | `3.4.0` | Command/filter decorators, filter classes, and all 16 lifecycle hook decorators (33 exports) | Section 5 |
| `astrbot.api.message_components` | `<=3.4.0` | All 30 message segment component classes (media, files, buttons, views, forwards, etc.) | Section 7 |
| `astrbot.api.interactive_ui` | `4.30.0` | Plugin interactive view declaration & return models (`ViewSpec`, `ViewResult`) | Section 7 |
| `astrbot.api.provider` | `<=3.4.0` | Provider base classes, request/response models, and decision models (19 exports) | Section 8 |
| `astrbot.api.agents` | `4.30.0` | Programmatic Agent runtime, input/output components, message segments, tools, and runtime events (74 exports) | Section 9 |
| `astrbot.api.web` | `4.26.0` | Plugin custom Web API request proxy and response helpers (10 exports) | Section 11 |
| `astrbot.api.util` | `3.4.36` | Multi-turn session waiter (`3.4.36`) plus `SessionFilter` & path helpers (added in `4.30.0`; 6 exports) | Section 11 |
| `astrbot.api.platform` | `<=3.4.0` | Platform adapter base class, message models, and registration decorator (9 exports, plus all message components) | Section 12 |

### Top-Level `astrbot.api` Exports (All 10 Symbols)

| Export | Introduced | Status | Description |
| --- | --- | --- | --- |
| `logger` | `<=3.4.0` | Recommended | Context-aware logger routed automatically to the calling plugin (`>=4.26.8` supports per-plugin levels; inside `Star`, `self.logger` is also available) |
| `AstrBotConfig` | `3.4.15` | Recommended | Dict-like wrapper for plugin and system configs with schema defaults and persistence (Section 6) |
| `llm_tool` | `<=3.4.0` | Recommended | `@llm_tool()` decorator for registering LLM function tools (alias of `@filter.llm_tool()`, Section 5) |
| `agent` | `4.0.0` | Unavailable → `agent-as-tool` | `@agent(name, instruction, tools=None, run_hooks=None)` is broken in `v4.30.4` (permission wrapping breaks `HandoffTool` dispatch and leaks on unload); use `FunctionTool` + `context.tool_loop_agent()` instead |
| `FunctionTool` | `4.0.0` | Recommended | Class-based LLM function tool base class (used with `context.add_llm_tools()`; `call()` since `4.5.2`, Section 9) |
| `ToolSet` | `4.0.0` | Recommended | Container for function tools passed to `llm_generate` / `tool_loop_agent` / `AgentRuntime` (Section 9) |
| `ToolExecResult` | `4.30.0` | Recommended | Return type alias for `FunctionTool.call()`: `str \| mcp.types.CallToolResult` |
| `BaseFunctionToolExecutor` | `4.0.0` | Advanced | Base class for custom tool execution pipelines (only usable when driving `ToolLoopAgentRunner` directly; `context.tool_loop_agent()` hardcodes the built-in executor), Section 9 |
| `html_renderer` | `<=3.5.0` | Deprecated → `context.html_renderer` | Global HTML/text-to-image renderer singleton (deprecated in source; prefer `self.html_render()` / `self.text_to_image()` or `self.context.html_renderer`), Section 10 |
| `sp` | `<=3.4.0` | Caution | Global `SharedPreferences` store (`session_get`/`session_put`/`global_get`/`global_put`) without plugin namespace isolation; prefer `Star.put_kv_data()` for plugin-private state |

## 4. `metadata.yaml`, `_conf_schema.json` & Platform IDs

### `metadata.yaml` Fields

| Field | Required | Type | Introduced | Description |
| --- | --- | --- | --- | --- |
| `name` | Yes | `str` | `<=3.4.0` | Unique plugin identifier (must be a valid non-keyword Python identifier, no hyphens `-`); combined with `author` to form `plugin_id` |
| `author` | Yes | `str` | `<=3.4.0` | Plugin author identifier (required; keep stable) |
| `desc` | Yes | `str` | `<=3.4.0` | Detailed plugin description (Markdown supported; also accepts `description` alias) |
| `version` | Yes | `str` | `<=3.4.0` | Semantic version string (e.g. `1.0.0`) |
| `repo` | No | `str` | `<=3.4.0` | Git repository URL (used for updates and marketplace publishing) |
| `display_name` | No | `str` | `4.5.0` | Human-readable display name in the WebUI and marketplace |
| `support_platforms` | No | `list[str]` | `4.17.6` | Declared compatible platform adapter IDs (from `ADAPTER_NAME_2_TYPE`) |
| `astrbot_version` | No | `str` | `4.17.6` | Supported AstrBot version range (PEP 440, no `v` prefix, e.g. `>=4.17.0`) |
| `short_desc` | No | `str` | `4.24.2` | One-line summary shown on marketplace cards |
| `views` | No | `list[ViewSpec]` | `4.30.0` | Visual plugin view declarations (`plugin_page` / `chat_message` / `chat_workbench` / `chat_workbench_with_launcher`); accepts legacy `pages` key |
| `category` | No | `str` | `4.30.0` | Marketplace category (`utility` / `ai_context` / `entertainment` / `game` / `media` / `productivity` / `integration` / `platform_adapter` / `provider_adapter` / `other`) |
| `contributors` | No | `list[PluginContributor]` | `4.30.0` | Contributor list, each with `name` and optional `contact` (`email` / `homepage`; URLs must use `https://`) |
| `links` | No | `dict` | `4.30.0` | Project URLs (`homepage` / `issues` / `documentation` / `community` / `funding`; all must use `https://`) |
| `dependencies` | No | `dict[str, str]` | `4.30.4` | Versioned dependencies on other AstrBot plugins using PEP 440 specifiers (keys are `author/name`, lowercased internally; provider `version` must be valid PEP 440 and prereleases are excluded by default) |

### `_conf_schema.json` Field Types (`DEFAULT_VALUE_MAP`)

| `type` | Default | Introduced | Description |
| --- | --- | --- | --- |
| `int` | `0` | `3.4.15` | Integer input (supports `slider`) |
| `float` | `0.0` | `3.4.15` | Floating-point input (supports `slider`) |
| `bool` | `False` | `3.4.15` | Boolean toggle |
| `string` | `''` | `3.4.15` | Single-line string (supports `options`, `secret` masking (`>=4.28.0`, also supported on `list`), and `_special`) |
| `text` | `''` | `3.4.15` | Multi-line text (supports `editor_mode` code editor) |
| `list` | `[]` | `3.4.15` | String list / multi-select (supports `options` / `labels` / `subtitles`, `secret` masking, and `_special`) |
| `file` | `[]` | `4.13.0` | File upload field (stored at runtime as `list[str]` of POSIX paths relative to `StarTools.get_data_dir()`, e.g. `files/<key>/<name>`; 500 MiB max per file) |
| `object` | `{}` | `3.4.15` | Nested config group (must include `"items"` or `KeyError` is raised; supports `collapsed: true` since `4.30.0`) |
| `template_list` | `[]` | `4.10.4` | Template-based structured dynamic list |
| `dict` | `{}` | `4.26.8` | Free-form key-value dictionary (`DEFAULT_VALUE_MAP` support since `4.26.8`; user-added key preservation since `4.28.0`) |

### `_conf_schema.json` Enhanced Features

| Feature | Introduced | Description |
| --- | --- | --- |
| `editor_mode` | `3.5.10` | Code editor widget (`editor_mode` / `editor_language` / `editor_theme`) |
| `condition` | `4.0.0` | Conditional visibility based on sibling field values (`{field_key: expected_value}`; inside nested `object` or `template_list`, only keys in the same scope are visible—not root keys) |
| `_special` | `4.0.0` | Built-in resource selectors (`select_provider` / `select_providers` / `select_provider_stt` / `select_provider_tts`; `4.30.4` adds `select_provider_embedding` / `select_provider_rerank` / `select_provider_decision`; plus `select_persona` / `select_knowledgebase` (stores knowledge base names `kb_name`, not `kb_id`) / `sender_id` / `umo`) |
| `slider` | `4.9.2` | Slider widget for `int` / `float` (`min` / `max` / `step`) |
| `secret` | `4.28.0` | Masked secret input with redacted display |
| `subtitles` | `4.29.1` | Localized subtitle metadata for `list` / `options` entries |
| `collapsed` | `4.30.0` | Default collapsed state for `object` sections (`collapsed: true`) |

### Supported `support_platforms` IDs (`ADAPTER_NAME_2_TYPE`)

| Platform ID | `PlatformAdapterType` Enum | Description |
| --- | --- | --- |
| `aiocqhttp` | `PlatformAdapterType.AIOCQHTTP` | OneBot v11 (aiocqhttp) |
| `qq_official` | `PlatformAdapterType.QQOFFICIAL` | Official QQ Bot (WebSocket) |
| `qq_official_webhook` | `PlatformAdapterType.QQOFFICIAL_WEBHOOK` | Official QQ Bot (Webhook) |
| `telegram` | `PlatformAdapterType.TELEGRAM` | Telegram |
| `wecom` | `PlatformAdapterType.WECOM` | WeCom (Enterprise WeChat) |
| `wecom_ai_bot` | `PlatformAdapterType.WECOM_AI_BOT` | WeCom AI Bot |
| `lark` | `PlatformAdapterType.LARK` | Feishu / Lark |
| `dingtalk` | `PlatformAdapterType.DINGTALK` | DingTalk |
| `discord` | `PlatformAdapterType.DISCORD` | Discord |
| `slack` | `PlatformAdapterType.SLACK` | Slack |
| `kook` | `PlatformAdapterType.KOOK` | KOOK |
| `vocechat` | `PlatformAdapterType.VOCECHAT` | VoceChat |
| `weixin_official_account` | `PlatformAdapterType.WEIXIN_OFFICIAL_ACCOUNT` | WeChat Official Account |
| `satori` | `PlatformAdapterType.SATORI` | Satori |
| `misskey` | `PlatformAdapterType.MISSKEY` | Misskey |
| `line` | `PlatformAdapterType.LINE` | LINE |
| `matrix` | `PlatformAdapterType.MATRIX` | Matrix |
| `weixin_oc` | `PlatformAdapterType.WEIXIN_OC` | WeChat Open Capability (`weixin_oc`) |
| `mattermost` | `PlatformAdapterType.MATTERMOST` | Mattermost |
| `webchat` | `PlatformAdapterType.WEBCHAT` | WebChat / ChatUI |
| — | `PlatformAdapterType.ALL` | Matches all platform adapters (for filters only; do not put in `support_platforms`) |

## 5. Event Decorators, Filters & Hooks (`astrbot.api.event.filter`)

> Import: `from astrbot.api.event import filter`. All handler decorators accept `priority: int = 0` (higher runs first) and `desc: str` (overrides handler description, defaulting to the docstring) via `**kwargs`. Stacking multiple filter decorators applies logical AND matching.

### 5.1 Command, Filter & Interaction Decorators

| Decorator / Type | Exact Signature or Members | Introduced | Description |
| --- | --- | --- | --- |
| `@filter.command` | `command(command_name: str \| None=None, sub_command: str \| None=None, alias: set \| None=None, **kwargs)` | `3.4.0` | Registers a standard command (subject to `wake_prefix`; do not stack two `@filter.command` decorators—use `alias`); parses annotated args (`bool` params must have a default or `"false"` evaluates `True`; unannotated required params raise `TypeError`; `= None` auto-casts digit strings to `int`) |
| `@filter.command_group` | `command_group(command_group_name: str \| None=None, sub_command: str \| None=None, alias: set \| None=None, **kwargs)` | `3.4.0` | Registers a command group exposing `@group.command(...)`, `@group.group(...)`, and `@group.custom_filter(...)`; place `custom_filter` **above** `command_group`/`group.command`, and put `@filter.permission_type` on subcommands rather than above `@filter.command_group` |
| `@filter.regex` | `regex(regex: str \| re.Pattern, **kwargs)` | `3.4.0` | Matches plain text via `re.search` after `wake_prefix` stripping (capture groups are not injected; re-run `re.search` in the handler) |
| `@filter.event_message_type` | `event_message_type(event_message_type: EventMessageType, **kwargs)` | `3.4.0` | Filters by message scope (backed by `EventMessageTypeFilter`) |
| `EventMessageType` | `GROUP_MESSAGE` / `PRIVATE_MESSAGE` / `OTHER_MESSAGE` / `ALL` | `3.4.0` | Bitflag enum for message scopes; combinable with `\|` (e.g. `GROUP_MESSAGE \| PRIVATE_MESSAGE`) |
| `@filter.platform_adapter_type` | `platform_adapter_type(platform_adapter_type: PlatformAdapterType \| str, **kwargs)` | `3.4.0` | Matches only the 20 built-in enum adapters listed in Section 4 (custom third-party adapters always evaluate `False`; check `event.get_platform_name()` instead) |
| `@filter.permission_type` | `permission_type(permission_type: PermissionType, raise_error: bool=True, **kwargs)` | `3.4.0` | Restricts execution by sender permission (`raise_error=True` replies with denial, `False` skips silently); **never combine flags with `\|`** (uses `==` comparison, so combined flags allow everyone) |
| `PermissionType` | `ADMIN` / `MEMBER` (`3.4.0`), `GROUP_ADMIN` / `SHARED_GROUP_ADMIN` (`>=4.28.1`) | `3.4.0` | Permission enum: AstrBot global admin, regular member, AstrBot global admin inside group chats (allows everyone in private chats—not platform group admin), or shared group admin |
| `@filter.custom_filter` | `custom_filter(custom_type_filter: type[CustomFilter] \| CustomFilterAnd \| CustomFilterOr, *args, **kwargs)` | `3.4.28` | Attaches a custom filter (`CustomFilter` subclass or `&`/`\|` combination; standalone instance raises `TypeError`; chaining 3+ filters requires instances `A() & B() & C()`; `raise_error` has no effect) |
| `CustomFilter` | `filter(self, event: AstrMessageEvent, cfg: AstrBotConfig) -> bool` | `3.4.28` | Base class for custom filters; supports `&` (AND) and `\|` (OR) composition |
| `@filter.button_action` | `button_action(action_id: str \| None=None, **kwargs)` | `4.29.4` | Handles cross-platform `Button` click interactions (`action_id=None` matches all button actions; button clicks do not trigger other message handlers or the default LLM) |
| `@filter.ui_action` | `ui_action(action_id: str \| None=None, **kwargs)` | `4.30.0` | Handles interactive view callbacks from this plugin's `views/` (must be defined in the plugin's main module; raised exception messages are redacted) |
| `@filter.llm_tool` / `@astrbot.api.llm_tool` | `llm_tool(name: str \| None=None, **kwargs)` | `<=3.4.0` | Registers an async method as an LLM tool; `Args:` accepts `string`/`number`/`object`/`array`/`boolean` and Python types `int`/`float`/`str`/`bool`/`dict`/`list` (**rejects `integer`**, never emits JSON Schema `"required"`, and multi-`yield` keeps only the last item) |
| `@astrbot.api.agent` | `agent(name: str, instruction: str, tools: list[str \| FunctionTool] \| None=None, run_hooks=None)` | `4.0.0` | **Unavailable**: broken in `v4.30.4` because permission wrapping prevents `HandoffTool` dispatch and leaks on unload; use the `agent-as-tool` `FunctionTool` + `context.tool_loop_agent()` pattern instead |

> **Tip**: `GreedyStr` (import via `from astrbot.core.star.filter.command import GreedyStr`) must be the final parameter with **no default value** (setting a default silently disables greedy capture); consecutive whitespace/newlines are collapsed to single spaces, and absent trailing text yields `""`.

### 5.2 All 16 Event Lifecycle Hooks (`EventType`)

> **Note**: Except for message handlers and `@filter.llm_tool` marked "Yes" below, **never include any `yield` statement inside a lifecycle hook** (even in an unreachable branch), as Python turns the function into an async generator and triggers `AssertionError`.

| Decorator | Callback Signature | `yield` Reply Allowed | Introduced | Trigger Timing & Notes |
| --- | --- | --- | --- | --- |
| `@filter.on_astrbot_loaded()` | `(self)` | No (no `event`; use `context.send_message()`) | `3.4.35` | Fired on cold boot after all providers and platforms initialize (**never fires on hot-reload or runtime plugin install**) |
| `@filter.on_platform_loaded()` | `(self)` | No (no `event`; use `context.send_message()`) | `4.1.0` | Fired **once per platform adapter instance** on startup and every platform reload (keep handler idempotent) |
| `@filter.command` / `command_group` / `regex` / `event_message_type` / `button_action` / `ui_action` | `(self, event: AstrMessageEvent, ...)` | Yes | `3.4.0` | Fired on inbound platform messages, button clicks, or UI view actions (`AdapterMessageEvent`) |
| `@filter.on_waiting_llm_request()` | `(self, event: AstrMessageEvent)` | No (use `await event.send()`) | `4.11.0` | Fired once LLM execution is selected but before acquiring the session queue lock; call `event.stop_event()` to cancel the LLM request |
| `@filter.on_llm_request()` | `(self, event: AstrMessageEvent, req: ProviderRequest)` | No (use `await event.send()`) | `<=3.4.0` | Fired before calling the LLM; mutate `req.system_prompt`, `contexts`, `extra_user_content_parts`, or `func_tool`; call `event.stop_event()` to cancel |
| `@filter.on_llm_response()` | `(self, event: AstrMessageEvent, resp: LLMResponse)` | No (use `await event.send()`) | `3.4.17` | Fired after the final LLM response (assistant message is already appended to context; in streaming mode, chunks have already streamed); mutate `resp.completion_text` or `result_chain` |
| `@filter.on_agent_begin()` | `(self, event: AstrMessageEvent, run_context: ContextWrapper[AstrAgentContext])` | No (use `await event.send()`) | `4.23.2` | Fired when the built-in Agent begins a run (not fired by `context.tool_loop_agent()`) |
| `@filter.on_agent_done()` | `(self, event: AstrMessageEvent, run_context: ContextWrapper[AstrAgentContext], response: LLMResponse \| None)` | No (use `await event.send()`) | `4.23.2` | Fired whenever the built-in Agent exits (completed, error, cancelled, or max steps; `response` may be `None`) |
| `@filter.on_decorating_result()` | `(self, event: AstrMessageEvent)` | No (use `await event.send()`) | `<=3.4.0` | Fired right before sending `event.get_result()` (guard against `None`; skipped by `event.send()`/`context.send_message()`; runs only at `STREAMING_FINISH` for streams) |
| `@filter.llm_tool()` / `@astrbot.api.llm_tool()` | `(self, event: AstrMessageEvent, ...)` | Yes (or return `str`) | `<=3.4.0` | Executed when the LLM invokes a registered function tool |
| `@filter.on_using_llm_tool()` | `(self, event: AstrMessageEvent, tool: FunctionTool, tool_args: dict \| None)` | No (use `await event.send()`) | `4.12.2` | Fired right before executing an LLM tool for logging, telemetry, or in-place `tool_args` mutation (**cannot block execution**; `event.stop_event()` and raised exceptions are ignored) |
| `@filter.on_llm_tool_respond()` | `(self, event: AstrMessageEvent, tool: FunctionTool, tool_args: dict \| None, tool_result: CallToolResult \| None)` | No (use `await event.send()`) | `4.12.2` | Fired right after an LLM tool finishes (`tool_result` is `mcp.types.CallToolResult \| None`, inspect `.content`/`.isError`; `event.clear_result()` runs beforehand) |
| `@filter.after_message_sent()` | `(self, event: AstrMessageEvent)` | No (use `await event.send()`) | `<=3.4.0` | Fired after a non-streaming yielded reply is sent (not fired for streams, direct `event.send()`/`context.send_message()`, or skipped empty chains; `event.get_result()` is still readable) |
| `@filter.on_plugin_error()` | `(self, event: AstrMessageEvent, plugin_name: str \| None, handler_name: str, error: Exception, traceback_text: str)` | No (use `await event.send()`) | `4.17.5` | Fired only when an `AdapterMessageEvent` plugin handler raises (not hooks, tools, lifecycle methods, or background tasks); call `event.stop_event()` to suppress the default error reply |
| `@filter.on_plugin_loaded()` | `(self, metadata: StarMetadata)` | No (no `event`) | `4.18.2` | Fired when any plugin loads (including disabled plugins where `activated=False` and `star_cls=None`; on cold boot, only observes plugins loaded after this listener) |
| `@filter.on_plugin_unloaded()` | `(self, metadata: StarMetadata)` | No (no `event`) | `4.18.2` | Fired when any previously activated plugin unloads, disables, reloads, or shuts down |

## 6. Core Plugin, Context & Event APIs

### `Star`

Import: `from astrbot.api.star import Star`

#### Public Attributes

| Attribute | Type | Introduced | Description |
| --- | --- | --- | --- |
| `self.context` | `Context` | `<=3.4.0` | Core AstrBot context object |
| `self.name` | `str` | `4.9.2` | Plugin name (injected before `__init__` since `4.17.3`, derived from normalized `plugin_id`) |
| `self.author` | `str` | `4.9.2` | Plugin author name (injected before `__init__` since `4.17.3`) |
| `self.plugin_id` | `str` | `4.17.3` | Canonical plugin identifier `author/name` (injected before `__init__`; actual namespace key for `Star` KV storage) |
| `self.logger` | `logging.Logger` | `4.26.8` | Per-plugin logger bound to this plugin (recommended) |

#### Public Methods (including `PluginKVStoreMixin`)

| Method Signature | Introduced | Status | Description |
| --- | --- | --- | --- |
| `async initialize(self) -> None` | `<=3.5.0` | Recommended | Called asynchronously when the plugin activates (on cold boot this runs before providers and platforms initialize; pair with `@filter.on_astrbot_loaded()` if you need providers/platforms) |
| `async terminate(self) -> None` | `3.4.35` | Recommended | Called asynchronously on disable, unload, or reload (**must be defined directly on the concrete `Star` subclass, not inherited from a base/mixin, and must not coexist with `__del__`**) |
| `async text_to_image(self, text: str, return_url: bool=True, template_name: str \| None=None, umo: str \| None=None) -> str` | `<=3.5.0` | Recommended | Renders text into an image (defaults to `return_url=True`; falls back to a local file path on network error, so pass to `event.image_result()`; built-in `template_name` values: `"base"`, `"astrbot_powershell"`, `"astrbot_vitepress"` without `.html`; `umo` since `4.29.0`) |
| `async html_render(self, tmpl: str, data: dict, return_url: bool=True, options: dict \| None=None, umo: str \| None=None) -> str` | `<=3.5.18` | Recommended | Renders an HTML + Jinja2 template to an image (no local fallback; `options` merges over `{"full_page": True, "type": "jpeg", "quality": 40}`—passing `type="png"` requires `"quality": None`; `clip` requires `x`/`y`/`width`/`height`; `umo` since `4.29.0`) |
| `async put_kv_data(self, key: str, value: SUPPORTED_VALUE_TYPES) -> None` | `4.9.2` | Recommended | Writes plugin-isolated KV data (SQLite JSON column accepts `str`/`int`/`float`/`bool`/`list`/`dict`/`None`; **passing `bytes` raises JSON serialization `TypeError`**—Base64-encode binary values) |
| `async get_kv_data(self, key: str, default: _VT) -> _VT \| None` | `4.9.2` | Recommended | Reads plugin-isolated KV data, returning `default` if absent (**`default` is a required argument**—omitting it raises `TypeError`; an explicitly stored `None` returns `None`, not `default`) |
| `async delete_kv_data(self, key: str) -> None` | `4.9.2` | Recommended | Deletes a plugin-isolated KV key (all keys auto-cleaned on uninstall since `4.26.2`) |
| `__del__(self) -> None` | `<=3.4.0` | Deprecated → `terminate()` | Legacy destructor cleanup hook |

### `StarMetadata`

> Import: `from astrbot.core.star import StarMetadata` (not exported from `astrbot.api.star`). Returned by `context.get_registered_star()`, `context.get_all_stars()`, and `@filter.on_plugin_loaded` / `on_plugin_unloaded`.

| Attribute | Type | Description |
| --- | --- | --- |
| `name` / `author` / `desc` / `short_desc` / `version` / `repo` | `str` / `str \| None` | Core fields parsed from `metadata.yaml` |
| `display_name` / `logo_path` | `str \| None` | UI display name and local logo path |
| `support_platforms` / `astrbot_version` / `dependencies` | `list[str]` / `str \| None` / `dict[str, SpecifierSet]` | Declared platform compatibility, AstrBot version constraint, and versioned plugin dependencies (`dependencies` since `4.30.4`) |
| `views` / `contributors` / `links` / `i18n` / `services` | `list` / `dict` | Declared views, contributors, project links, i18n resources, and declared service IDs (`services` since `4.30.4`) |
| `plugin_id` (`@property`) | `str` | Canonical plugin ID (`author/name`) |
| `star_cls` / `star_cls_type` / `module` | `Star \| None` / `type` / `ModuleType \| None` | Loaded plugin instance, class object, and module (`star_cls` is `None` whenever `activated` is `False`) |
| `config` | `AstrBotConfig \| None` | Plugin configuration object (when `_conf_schema.json` is present) |
| `activated` / `initialized` / `reserved` | `bool` | Whether active / whether `initialize()` completed (since `4.30.4`) / whether built-in reserved plugin |
| `module_path` / `root_dir_name` / `star_handler_full_names` | `str` / `list[str]` | Python module path, plugin directory name, and registered handler names |

### `Context`

Import: `from astrbot.api.star import Context`

#### Public Attributes

| Attribute | Alias | Introduced | Description |
| --- | --- | --- | --- |
| `context.conversations` | `conversation_manager` | `4.30.0` | Event-sourced conversation manager (`ConversationManager`, Section 10) |
| `context.persona_manager` | — | `4.0.0` | Persona & folder manager (`PersonaManager`, Section 10) |
| `context.kb_manager` | — | `4.5.0` | Built-in knowledge base & retrieval manager (`KnowledgeBaseManager`, Section 10) |
| `context.cron_manager` | — | `4.14.0` | Scheduled / one-shot future job manager (`CronJobManager`, Section 10) |
| `context.service` | — | `4.30.4` | Cross-plugin typed service registry (`PluginServiceRegistry`, Section 10) |
| `context.message_history_manager` | — | `4.0.0` | Persistent platform chat history manager (`PlatformMessageHistoryManager`; group history & `insert_message_chain()` since `4.27.0`, `count()` since `4.29.0`, Section 10) |
| `context.decision` | — | `4.29.4` | Structured decision model service (`DecisionService`, Section 8) |
| `context.agent` | — | `4.30.0` | Programmatic Agent runtime service (`AgentService`, Section 9) |
| `context.html_renderer` | — | `4.29.0` | Underlying HTML / T2I renderer (`HtmlRenderer`, Section 10) |
| `context.platform_manager` | — | `<=3.4.0` | Platform adapter manager (`PlatformManager`, Section 10) |
| `context.provider_manager` | — | `<=3.4.0` | Model provider manager (`ProviderManager`, Section 10) |
| `context.astrbot_config_mgr` | — | `4.0.0` | Per-session multi-profile config manager (`AstrBotConfigManager`, Section 10) |
| `context.registered_web_apis` | — | `3.5.12` | List of plugin Web routes registered via `register_web_api()` |

#### Public Methods (All 37 Methods)

| Method Signature | Introduced | Status | Description |
| --- | --- | --- | --- |
| `async llm_generate(self, *, chat_provider_id: str, prompt: str \| None=None, image_urls: list[str] \| None=None, audio_urls: list[str] \| None=None, tools: ToolSet \| None=None, system_prompt: str \| None=None, contexts: list[Message] \| None=None, **kwargs: Any) -> LLMResponse` | `4.5.7` | Recommended | Calls a chat provider for a single completion without running a tool loop (raises `astrbot.core.exceptions.ProviderNotFoundError` if provider is missing) |
| `async tool_loop_agent(self, *, event: AstrMessageEvent, chat_provider_id: str, prompt: str \| None=None, image_urls: list[str] \| None=None, audio_urls: list[str] \| None=None, extra_user_content_parts: list[ContentPart] \| None=None, tools: ToolSet \| None=None, system_prompt: str \| None=None, contexts: Sequence[Message \| dict[str, Any]] \| None=None, max_steps: int=128, tool_call_timeout: int=120, **kwargs: Any) -> LLMResponse` | `4.5.7` | Recommended | Runs a multi-step tool-calling Agent loop until a final response is produced (does not forward `temperature`/`max_tokens` and skips `@filter.on_llm_request` / `on_using_llm_tool` / `on_agent_*` hooks) |
| `async get_current_chat_provider_id(self, umo: str) -> str` | `4.5.7` | Recommended | Returns the active chat provider ID for the given UMO (raises `ProviderNotFoundError` if unconfigured) |
| `get_registered_star(self, star_name: str) -> StarMetadata \| None` | `<=3.4.0` | Recommended | Looks up a loaded plugin's `StarMetadata` by name |
| `get_all_stars(self) -> list[StarMetadata]` | `<=3.4.0` | Recommended | Returns `StarMetadata` for all loaded plugins |
| `async reload_star(self, star_name: str) -> tuple[bool, str \| None]` | `4.30.4` | Recommended | Loads or hot-reloads a plugin by `metadata.yaml` `name` (not `author/name`), returning `(success, error_message)`; **never `await` inside `initialize()` or `terminate()` (`_pm_lock` deadlock)** |
| `get_llm_tool_manager(self) -> FunctionToolManager` | `<=3.4.0` | Recommended | Returns `FunctionToolManager` (registered tools and MCP manager, Section 10) |
| `async activate_llm_tool_async(self, name: str) -> bool` | `4.27.3` | Recommended | Asynchronously enables a registered function tool |
| `async deactivate_llm_tool_async(self, name: str) -> bool` | `4.27.3` | Recommended | Asynchronously disables a registered function tool |
| `get_provider_by_id(self, provider_id: str) -> Provider \| TTSProvider \| STTProvider \| EmbeddingProvider \| RerankProvider \| DecisionProvider \| None` | `<=3.4.0` | Recommended | Looks up any provider instance (LLM, TTS, STT, Embedding, Rerank, or Decision) by ID |
| `get_all_providers(self) -> list[Provider]` | `<=3.4.0` | Recommended | Lists all chat model providers |
| `get_all_tts_providers(self) -> list[TTSProvider]` | `<=3.5.0` | Recommended | Lists all TTS providers |
| `get_all_stt_providers(self) -> list[STTProvider]` | `<=3.5.0` | Recommended | Lists all STT providers |
| `get_all_embedding_providers(self) -> list[EmbeddingProvider]` | `3.5.23` | Recommended | Lists all Embedding providers |
| `get_all_rerank_providers(self) -> list[RerankProvider]` | `4.30.4` | Recommended | Lists all Rerank providers |
| `async get_using_provider_async(self, umo: str \| None=None, *, locale: str='zh-CN') -> Provider \| None` | `4.27.3` | Recommended | Asynchronously resolves the active chat provider for a session |
| `async get_using_tts_provider_async(self, umo: str \| None=None) -> TTSProvider \| None` | `4.27.3` | Recommended | Asynchronously resolves the active TTS provider (returns `None` when WebUI auto-TTS toggle is off; fall back to `get_all_tts_providers()`) |
| `async get_using_stt_provider_async(self, umo: str \| None=None) -> STTProvider \| None` | `4.27.3` | Recommended | Asynchronously resolves the active STT provider (returns `None` when auto-STT toggle is off; fall back to `get_all_stt_providers()`) |
| `get_config(self, umo: str \| None=None) -> AstrBotConfig` | `4.0.0` | Recommended | Returns the default config or the effective config for a UMO (returns a read-only snapshot inside handlers—calling `save_config()` raises `ValueError`) |
| `async get_locale(self, umo: str \| None=None) -> str` | `4.30.0` | Recommended | Asynchronously resolves the active reply locale (`zh-CN` / `en-US`) for a UMO or current event |
| `async send_message(self, session: str \| MessageSession, message_chain: MessageChain) -> bool` | `<=3.4.1` | Recommended | Proactively sends a `MessageChain` to a UMO or `MessageSession`; returns whether a matching running platform was found (bypasses `ResultDecorateStage`/`RespondStage`, so `use_t2i` and message hooks do not run) |
| `add_llm_tools(self, *tools: FunctionTool) -> None` | `4.5.1` | Recommended | Registers class-based `FunctionTool` instances |
| `register_web_api(self, route: str, view_handler: WebApiHandler, methods: list[str], desc: str) -> None` | `3.5.12` | Recommended | Registers a custom plugin HTTP API route (pair with `astrbot.api.web`) |
| `get_event_queue(self) -> Queue` | `<=3.4.0` | Recommended | Returns the inbound platform event queue |
| `get_platform_inst(self, platform_id: str) -> Platform \| None` | `4.0.0` | Recommended | Returns a platform adapter instance by unique `platform_id` |
| `get_db(self) -> BaseDatabase` | `<=3.4.0` | Recommended | Returns the core AstrBot database accessor |
| `register_provider(self, provider: Provider) -> None` | `<=3.4.0` | Recommended | Dynamically registers a chat `Provider` instance |
| `activate_llm_tool(self, name: str) -> bool` | `<=3.4.0` | Deprecated → `activate_llm_tool_async` | Sync tool activation |
| `deactivate_llm_tool(self, name: str) -> bool` | `<=3.4.0` | Deprecated → `deactivate_llm_tool_async` | Sync tool deactivation |
| `get_using_provider(self, umo: str \| None=None) -> Provider \| None` | `<=3.4.0` | Deprecated → `get_using_provider_async` | Sync active chat provider getter |
| `get_using_tts_provider(self, umo: str \| None=None) -> TTSProvider \| None` | `<=3.5.0` | Deprecated → `get_using_tts_provider_async` | Sync active TTS provider getter |
| `get_using_stt_provider(self, umo: str \| None=None) -> STTProvider \| None` | `<=3.5.0` | Deprecated → `get_using_stt_provider_async` | Sync active STT provider getter |
| `get_platform(self, platform_type: PlatformAdapterType \| str) -> Platform \| None` | `3.4.35` | Deprecated → `get_platform_inst` | Lookup adapter by platform type (deprecated since `4.0.0`) |
| `register_llm_tool(self, name, func_args, desc, func_obj) -> None` | `<=3.4.0` | Deprecated → `@filter.llm_tool()` | Legacy functional tool registration |
| `unregister_llm_tool(self, name: str) -> None` | `<=3.4.0` | Deprecated → `deactivate_llm_tool_async` | Legacy tool unregistration |
| `register_commands(self, star_name, command_name, desc, priority, awaitable, use_regex=False, ignore_prefix=False) -> None` | `<=3.4.0` | Deprecated → `@filter.command()` | Legacy functional command registration (deprecated since `3.4.0`) |
| `register_task(self, task: Awaitable, desc: str) -> None` | `<=3.4.0` | Deprecated → `asyncio.create_task()` | Legacy background task helper |

### `StarTools`

Import: `from astrbot.api.star import StarTools`

| Method Signature | Introduced | Status | Description |
| --- | --- | --- | --- |
| `@classmethod get_data_dir(cls, plugin_name: str \| None=None) -> Path` | `3.5.3` | Recommended | Creates and returns `data/plugin_data/{plugin_name}` (auto-detection when `plugin_name` is omitted only works in the `Star` main module—pass `plugin_name` explicitly from submodules; preserves raw `metadata.name` casing) |
| `@classmethod async send_message(cls, session: str \| MessageSession, message_chain: MessageChain) -> bool` | `3.5.3` | Recommended | Convenience wrapper to proactively send a message to a UMO (returns whether a running platform matched; bypasses result decoration) |
| `@classmethod async create_message(cls, type: str, self_id: str, session_id: str, sender: MessageMember, message: list[BaseMessageComponent], message_str: str, message_id: str='', raw_message: object=None, group_id: str='') -> AstrBotMessage` | `3.5.3` | Recommended | Constructs an `AstrBotMessage` (`type` accepts only `"GroupMessage"`, `"FriendMessage"`, or `"OtherMessage"`; set `group_id` for group messages) |
| `@classmethod async create_event(cls, abm: AstrBotMessage, platform: str='aiocqhttp', is_wake: bool=True) -> None` | `3.5.3` | Recommended | Dispatches a synthetic event via platform instance ID (preferred) or adapter type name (**default `is_wake=True` skips `WakingCheckStage`, preventing `@filter.command` and default LLM from running—pass `is_wake=False` to trigger commands/LLM**) |
| `@classmethod async activate_llm_tool_async(cls, name: str) -> bool` | `4.27.3` | Recommended | Asynchronously enables a function tool |
| `@classmethod async deactivate_llm_tool_async(cls, name: str) -> bool` | `4.27.3` | Recommended | Asynchronously disables a function tool |
| `@classmethod activate_llm_tool(cls, name: str) -> bool` | `3.5.3` | Deprecated → `activate_llm_tool_async` | Sync tool activation |
| `@classmethod deactivate_llm_tool(cls, name: str) -> bool` | `3.5.3` | Deprecated → `deactivate_llm_tool_async` | Sync tool deactivation |
| `@classmethod register_llm_tool(cls, name, func_args, desc, func_obj) -> None` | `3.5.3` | Deprecated → `@filter.llm_tool()` | Delegates to deprecated `context.register_llm_tool` |
| `@classmethod unregister_llm_tool(cls, name: str) -> None` | `3.5.3` | Deprecated → `deactivate_llm_tool_async` | Delegates to deprecated `context.unregister_llm_tool` |

### `AstrBotConfig`

Import: `from astrbot.api import AstrBotConfig` (injected via `__init__(self, context: Context, config: AstrBotConfig)` or returned by `context.get_config(umo)`; subclasses `dict`)

| Member Signature | Introduced | Description |
| --- | --- | --- |
| `config[key]` / `config.get(key, default)` | `3.4.15` | Standard dictionary access to configuration values |
| `save_config(self, replace_config: dict \| None=None, *, indent: int=2) -> None` | `3.4.15` | Synchronously writes config back to disk (`replace_config` merges via `dict.update()` rather than full replacement; storing `None` resets the key to schema default on next load) |
| `async save_config_async(self, replace_config: dict \| None=None, *, indent: int=2) -> bool` | `4.26.7` | Asynchronously persists the config file (also merges `replace_config`; raises `ValueError` on read-only snapshots) |
| `check_exist(self) -> bool` | `3.4.15` | Returns whether the backing config file exists on disk |
| `check_config_integrity(self, refer_conf: dict, conf: dict, path='', schema: dict \| None=None)` | `3.4.15` | Fills missing keys from defaults/schema and validates integrity |
| `schema` / `config_path` / `default_config` (attributes) | `3.4.15` | Active schema definition, backing JSON file path, and default config dict |

### `AstrMessageEvent`

Import: `from astrbot.api.event import AstrMessageEvent`

#### Common Public Attributes

| Attribute | Type | Description |
| --- | --- | --- |
| `message_obj` | `AstrBotMessage` | Underlying platform message wrapper (`raw_message`, `message_id`, `timestamp`, `sender`, `group`, etc.) |
| `message_str` | `str` | Plain text message content (equivalent to `event.get_message_str()`) |
| `platform_meta` | `PlatformMetadata` | Platform adapter metadata (`id`, `name`, etc.) |
| `session` | `MessageSession` | Structured session identifier |
| `created_at` | `float` | Event creation timestamp (seconds) |
| `is_at_or_wake_command` | `bool` | Whether triggered via `@bot` mention or wake prefix |
| `role` | `str` | Sender permission role (`"admin"` or `"member"`) |
| `plugins_name` | `list[str] \| None` | Optional plugin allowlist restricted to this event (`None` means all enabled plugins) |

#### Public Methods

| Method Signature | Introduced | Status | Description |
| --- | --- | --- | --- |
| `@property unified_msg_origin -> str` | `<=3.4.0` | Recommended | Unified message origin (UMO); note that `unique_session` alters group UMOs to include the sender ID |
| `@property session_id -> str` | `<=3.4.0` | Recommended | Current session ID (may be rewritten by session isolation; use `get_group_id()` for group identity) |
| `get_platform_name(self) -> str` | `<=3.4.0` | Recommended | Returns platform adapter type name (e.g. `aiocqhttp`, `telegram`) |
| `get_platform_id(self) -> str` | `4.0.0` | Recommended | Returns unique platform adapter instance ID (pair with `context.get_platform_inst()`) |
| `get_message_str(self) -> str` | `<=3.4.0` | Recommended | Returns plain text message content |
| `get_message_outline(self) -> str` | `<=3.4.0` | Recommended | Returns message summary with media placeholders (e.g. `[图片]`) |
| `get_messages(self) -> list[BaseMessageComponent]` | `<=3.4.0` | Recommended | Returns the full list of inbound message components |
| `is_button_interaction(self) -> bool` | `4.29.4` | Recommended | Checks whether this event is a cross-platform button click |
| `get_button_interaction(self) -> ButtonInteraction \| None` | `4.29.4` | Recommended | Returns the `ButtonInteraction` payload if present |
| `get_ui_interaction(self) -> UIInteraction \| None` | `4.30.0` | Recommended | Returns the `UIInteraction` callback payload from a plugin view |
| `view_result(self, *, data: dict, name: str \| None=None, text: str='', title: str='') -> ViewResult` | `4.30.0` | Recommended | Creates a named interactive view (with `name`) or updates the current card in place (without `name`) |
| `get_message_type(self) -> MessageType` | `<=3.4.0` | Recommended | Returns `MessageType` (`GROUP_MESSAGE` / `FRIEND_MESSAGE` / `OTHER_MESSAGE`) |
| `get_session_id(self) -> str` | `<=3.4.0` | Recommended | Returns session ID |
| `get_group_id(self) -> str` | `<=3.4.0` | Recommended | Returns raw group ID (empty string in private chats; always use this to key group-scoped data) |
| `get_self_id(self) -> str` | `<=3.4.0` | Recommended | Returns bot self ID |
| `get_sender_id(self) -> str` | `<=3.4.0` | Recommended | Returns sender user ID |
| `get_sender_name(self) -> str` | `<=3.4.0` | Recommended | Returns sender display name / nickname |
| `set_extra(self, key, value) -> None` | `<=3.4.0` | Recommended | Attaches custom key-value data for the lifetime of this event (prefix keys such as `"my_plugin:key"` to avoid colliding with internal pipeline keys) |
| `get_extra(self, key: str \| None=None, default=None) -> Any` | `<=3.4.0` | Recommended | Reads attached event data (`key=None` returns the live mutable internal dict, not a copy) |
| `clear_extra(self) -> None` | `<=3.4.0` | Caution | Clears the entire `_extras` dict, including framework pipeline state; avoid calling in regular plugins |
| `track_temporary_local_file(self, path: str) -> None` | `4.22.0` | Recommended | Registers a local temp file (files only, not directories) for automatic removal in the event pipeline's `finally` block |
| `untrack_temporary_local_file(self, path: str) -> None` | `4.28.1` | Recommended | Unregisters a temp file from auto-cleanup (required before passing an inbound media path to a background `asyncio.create_task()`) |
| `is_private_chat(self) -> bool` | `<=3.4.0` | Recommended | Checks whether the message is from a private chat |
| `is_wake_up(self) -> bool` | `<=3.4.0` | Recommended | Checks whether the event passed the wake-up stage |
| `is_admin(self) -> bool` | `<=3.4.0` | Recommended | Checks whether the sender is an AstrBot admin |
| `async send(self, message: MessageChain) -> None` | `<=3.4.0` | Recommended | Immediately sends a `MessageChain` (do not pass a raw `str`; sets `_has_send_oper=True` to suppress default LLM and bypasses `on_decorating_result`/`use_t2i`) |
| `async send_streaming(self, generator: AsyncGenerator[MessageChain, None], use_fallback: bool=False) -> None` | `3.5.3` | Recommended | Sends a streaming reply (yield incremental delta `MessageChain`s; `MessageChain(type="break")` flushes a segment; on non-streaming adapters, `use_fallback=False` buffers into one combined message while `use_fallback=True` enables sentence-segmented streaming; base class is a no-op) |
| `async send_typing(self) -> None` | `4.16.0` | Recommended | Sends a "typing" indicator (implemented natively only on `telegram`, `webchat`, and `weixin_oc`; no-op elsewhere) |
| `async stop_typing(self) -> None` | `4.22.2` | Recommended | Stops the "typing" indicator (implemented only on `weixin_oc`; no-op elsewhere) |
| `async react(self, emoji: str) -> None` | `4.3.0` | Recommended | Adds an emoji reaction (native only on `discord`, `telegram`, and `lark`—**`lark` requires Feishu `emoji_type` names like `"THUMBSUP"`, not Unicode**; the other 17 adapters fall back to sending a normal chat message and suppressing default LLM) |
| `async get_group(self, group_id: str \| None=None, **kwargs) -> Group \| None` | `<=3.4.0` | Recommended | Asynchronously fetches `Group` metadata (`None` in private chats; all fields except `group_id` may be `None`, and several adapters omit `members`) |
| `set_result(self, result: MessageEventResult \| str) -> None` | `<=3.4.0` | Recommended | Sets the pending `MessageEventResult` (do not pass `ViewResult`) |
| `get_result(self) -> MessageEventResult \| None` | `<=3.4.0` | Recommended | Returns the current `MessageEventResult` |
| `clear_result(self) -> None` | `<=3.4.0` | Recommended | Clears the current event result |
| `stop_event(self) -> None` | `<=3.4.0` | Recommended | Stops propagation to downstream plugins and default LLM (**always `yield` your reply BEFORE calling `stop_event()`**, or the reply will be dropped) |
| `continue_event(self) -> None` | `<=3.4.0` | Recommended | Resumes event propagation |
| `is_stopped(self) -> bool` | `<=3.4.0` | Recommended | Returns whether event propagation has been stopped |
| `should_call_llm(self, call_llm: bool) -> None` | `3.4.31` | Recommended | **Inverted boolean polarity**: pass `True` to **suppress** the default LLM pipeline; `False` (default) allows it to run; yielding a result or calling `event.send()` also suppresses default LLM |
| `make_result(self) -> MessageEventResult` | `<=3.4.0` | Recommended | Creates an empty `MessageEventResult` for fluent chaining |
| `plain_result(self, text: str) -> MessageEventResult` | `<=3.4.0` | Recommended | Creates a single plain-text reply result |
| `image_result(self, url_or_path: str) -> MessageEventResult` | `<=3.4.0` | Recommended | Creates a single image reply result (requires `str`, not `Path`, `file://`, or `base64://`; auto-detects `http` URL vs local path) |
| `chain_result(self, chain: list[BaseMessageComponent]) -> MessageEventResult` | `<=3.4.0` | Recommended | Creates a reply result from a component list |
| `request_llm(...) -> ProviderRequest` | `<=3.4.0` | Deprecated → `llm_generate` / `agent.run_turn` | Legacy event-level `ProviderRequest` builder (deprecated since `4.14.1`) |

> Note: `AstrMessageEvent` also defines internal pipeline helpers `cleanup_temporary_local_files()` and `process_buffer()`, which plugins do not need to call directly.

### `MessageChain`, `MessageEventResult` & Result Enums

Import: `from astrbot.api.event import MessageChain, MessageEventResult, EventResultType, ResultContentType`

#### `MessageChain` Methods

| Method Signature | Introduced | Status | Description |
| --- | --- | --- | --- |
| `derive(self, chain: list[BaseMessageComponent] \| None=None) -> MessageChain` | `4.24.2` | Recommended | Creates a plain `MessageChain` (even when called on `MessageEventResult`; `chain=None` creates an empty chain rather than a copy) |
| `message(self, message: str) -> MessageChain` | `<=3.4.0` | Recommended | Appends a `Plain` text component |
| `at(self, name: str, qq: str \| int) -> MessageChain` | `3.5.1` | Recommended | Appends an `At` mention component |
| `at_all(self) -> MessageChain` | `3.5.1` | Recommended | Appends an `AtAll` mention component |
| `url_image(self, url: str) -> MessageChain` | `<=3.4.0` | Recommended | Appends a remote URL image component |
| `file_image(self, path: str) -> MessageChain` | `<=3.4.0` | Recommended | Appends a local file image component |
| `base64_image(self, base64_str: str) -> MessageChain` | `<=3.5.0` | Recommended | Appends a Base64-encoded image component (pass raw Base64 **without** `base64://` or `data:image/...;base64,` prefixes) |
| `use_t2i(self, use_t2i: bool) -> MessageChain` | `<=3.4.0` | Recommended | Toggles text-to-image rendering (only applies to `yield`ed replies exceeding the word threshold; ignored by `event.send()` and `context.send_message()`) |
| `use_markdown(self, use: bool \| None=True) -> MessageChain` | `4.24.2` | Recommended | Controls Markdown delivery (e.g., force plain text for Official QQ proactive messages) |
| `get_plain_text(self, with_other_comps_mark: bool=False) -> str` | `<=3.4.0` | Recommended | Extracts plain text from the chain (joins `Plain` segments with a single space `" "`) |
| `squash_plain(self) -> MessageChain \| None` | `3.5.3` | Recommended | Merges all `Plain` segments in place into the first `Plain` even across non-`Plain` segments (returns `None` if empty) |
| `error(self, message: str)` | `<=3.4.0` | Deprecated → `message()` | Appends error text (deprecated) |

> **Tip**: Never `yield MessageChain(...)` directly from a handler—the pipeline only delivers `MessageEventResult` and silently drops plain `MessageChain`. Always yield `event.make_result()...` or `event.chain_result([...])`.

#### `MessageEventResult` Methods & Enums (subclasses `MessageChain`)

| Symbol / Method Signature | Introduced | Description |
| --- | --- | --- |
| `stop_event(self) -> MessageEventResult` | `<=3.4.0` | Marks the result as `EventResultType.STOP` (**never `yield event.plain_result("...").stop_event()`**—the reply will be silently dropped; `yield` first, then call `event.stop_event()`) |
| `continue_event(self) -> MessageEventResult` | `<=3.4.0` | Marks the result as `EventResultType.CONTINUE` |
| `is_stopped(self) -> bool` | `<=3.4.0` | Checks whether the result is `STOP` |
| `set_async_stream(self, stream: AsyncGenerator) -> MessageEventResult` | `3.5.3` | Attaches a streaming async generator (**must also chain `.set_result_content_type(ResultContentType.STREAMING_RESULT)` to take effect**) |
| `set_result_content_type(self, typ: ResultContentType) -> MessageEventResult` | `<=3.5.0` | Sets `result_content_type` metadata |
| `is_llm_result(self) -> bool` | `<=3.5.0` | Checks whether the result was generated by an LLM |
| `is_model_result(self) -> bool` | `4.19.2` | Checks whether the result came from a model or third-party Agent Runner |
| `EventResultType` | `<=3.4.0` | Propagation enum: `CONTINUE` / `STOP` |
| `ResultContentType` | `<=3.5.0` | Content kind enum: `LLM_RESULT` / `AGENT_RUNNER_ERROR` / `GENERAL_RESULT` / `STREAMING_RESULT` / `STREAMING_FINISH` |

## 7. Message Components & Interactive Views (`astrbot.api.message_components` & `astrbot.api.interactive_ui`)

### 7.1 All Message Components (`astrbot.api.message_components`, 30 Classes)

Import: `import astrbot.api.message_components as Comp`

#### Core, Media & Interactive Components

| Component Class | Key Fields | Common Methods | Introduced | Description |
| --- | --- | --- | --- | --- |
| `ComponentType` | Enum of all segment type identifiers | — | `<=3.4.0` | Message segment `type` enum |
| `BaseMessageComponent` | `type` | `toDict()` / `async to_dict()` | `<=3.4.0` | Abstract base class for all message segments |
| `Plain` | `text: str` | `toDict()` / `async to_dict()` | `<=3.4.0` | Plain text segment |
| `Image` | `file`, `url`, `path` | `fromURL(url)` / `fromFileSystem(path)` / `fromBase64(b64)` / `fromBytes(b)` / `fromIO(io)` / `async convert_to_file_path()` / `async convert_to_base64()` / `async register_to_file_service()` | `<=3.4.0` | Image segment (`fromBase64` takes raw Base64; `register_to_file_service()` requires `callback_api_base`) |
| `Record` | `file`, `url`, `text`, `path` | `fromFileSystem(path)` / `fromURL(url)` / `fromBase64(b64)` / `async convert_to_file_path()` / `async convert_to_base64()` / `async register_to_file_service()` | `<=3.4.0` | Voice / audio segment (no `fromBytes`/`fromIO`; `RespondStage` always dispatches `Record` separately) |
| `Video` | `file`, `url`, `cover`, `path` | `fromFileSystem(path)` / `fromURL(url)` / `fromBase64(b64)` / `async convert_to_file_path()` / `async register_to_file_service()` | `<=3.4.0` | Video segment (no `fromBytes`/`fromIO`/`convert_to_base64()`) |
| `File` | `name` (required), `file_`, `url` | `async get_file(allow_return_url=False)` / `async register_to_file_service()` | `<=3.5.0` | File attachment segment (no `from*` factories; pass `url=` rather than `file=` for remote URLs; use `await get_file()` inside async handlers since `.file` returns `""`) |
| `Button` | `id`, `label`, `action`, `style` (`Button.Style`: `DEFAULT`/`PRIMARY`/`SUCCESS`/`DANGER`) | `toDict()` | `4.29.4` | Cross-platform interactive button (keyword-only constructor; `CallbackAction.data` requires strict JSON without `NaN`/`Inf`) |
| `ActionRow` | `buttons`, `fallback_text`, `action_timeout` | `action_expires_at` / `toDict()` | `4.29.4` | Row of portable buttons (keyword-only; **must be paired with a non-empty `Plain` or media segment when yielded**, otherwise `RespondStage` drops it as empty) |
| `ButtonInteraction` | `action_id`, `data`, `interaction_id`, `source_message_id`, `callback_data` | — | `4.29.4` | Inbound button click payload (`event.get_button_interaction()`) |
| `InteractiveView` | `view_id`, `module`, `name`, `version`, `fallback_text`, `title` | — | `4.30.0` | Outbound reference to a persisted interactive view (typically emitted via `event.view_result()`) |
| `ViewContext` | `id`, `name`, `version`, `revision`, `data` | — | `4.30.0` | Persisted snapshot of the view that triggered an action (`UIInteraction.view`) |
| `UIInteraction` | `action_id`, `interaction_id`, `data`, `source`, `source_message_id`, `view` | — | `4.30.0` | Inbound authenticated action payload from a plugin view (`event.get_ui_interaction()`) |

#### Mentions, Replies, Forwards & Platform-Specific Segments

> **Tip**: Except for `Node`, `Nodes`, `Dice`, `RPS`, `Shake`, and `Json`, all classes below accept keyword arguments only. Chains containing only `At`, `AtAll`, or `Reply` are dropped as empty by `RespondStage`—always pair them with a non-empty `Plain` or media segment when yielding.

| Component Class | Key Fields | Description |
| --- | --- | --- |
| `At` | `qq` (required), `name` | Mentions (`@`) a specific user |
| `AtAll` | `qq` (default `"all"`) | Mentions all members in a group (pair with `Plain` or media) |
| `Reply` | `id` (required), `chain`, `sender_id`, `sender_nickname`, `time`, `message_str`, `text`, `qq`, `seq` | Quotes / replies to a message ID (pair with `Plain` or media) |
| `Face` | `id` (required) | Built-in platform emoji/sticker ID (e.g., QQ classic faces) |
| `Poke` | `id` (required non-zero target ID), `qq`, `_type` (set post-init) | Poke / nudge segment (`_type` defaults to `"126"`; assign `poke._type = ...` after init because Pydantic ignores `_type=` in `__init__`) |
| `Forward` | `id` (required) | Merged forward message reference ID |
| `Node` | `id`, `name`, `uin`, `content`, `seq`, `time` | Single entry in a merged forward message |
| `Nodes` | `nodes: list[Node]` | Collection of `Node` items forming a merged forward message |
| `Music` | `_type` (set post-init: `"qq"`/`"163"`/`"xm"`/`"custom"`), `id`, `url`, `audio`, `title`, `content`, `image` | Music share card (`custom` requires `url`/`audio`/`title`; assign `music._type = ...` after init) |
| `Share` | `url` (required), `title` (required), `content`, `image` | Link share card segment |
| `Location` | `lat` (required), `lon` (required), `title`, `content` | Geographic location segment |
| `Contact` | `_type` (set post-init: `"qq"`/`"group"`), `id` (required) | Friend / group contact card (assign `contact._type = ...` after init) |
| `Dice` | `type` | Dice roll magic emoji (platform-dependent, e.g. OneBot) |
| `RPS` | `type` | Rock-Paper-Scissors magic emoji (platform-dependent, e.g. OneBot) |
| `Shake` | `type` | Window shake / nudge segment (platform-dependent) |
| `Json` | `data` (non-empty `dict` or valid JSON `str`) | Platform-native raw JSON card segment |
| `Unknown` | `text` (required) | Fallback representation for unrecognized inbound segments |

### 7.2 Interactive View Models (`astrbot.api.interactive_ui`)

Import: `from astrbot.api.interactive_ui import ViewSpec, ViewResult` (introduced in `4.30.0`)

| Class / Member | Fields & Methods | Description |
| --- | --- | --- |
| `ViewSpec` | `name: str` (regex `^[a-zA-Z0-9_-]+$`), `target: Literal['chat_message', 'chat_workbench', 'chat_workbench_with_launcher', 'plugin_page']`, `title: str`, `description: str`, `icon: str \| None` (`>=4.30.4`), `version: int = 1`, `actions: list[str]`; property `entry -> Path` | Declares a plugin view (forbids extra fields; `plugin_page` forbids `actions` and uses plugin Web APIs instead; `icon` **applies only to `plugin_page`, resolves relative to the plugin root**, and allows `.png`/`.webp`/`.svg` only; `entry` resolves to `views/{name}/index.html`) |
| `ViewResult` | `name: str \| None`, `data: dict[str, Any]`, `text: str = ''`, `title: str = ''` | Returned by `event.view_result(...)` (must be called in the plugin's main module and yielded/returned—never passed to `event.send()`/`set_result()`); setting `name` creates a new card, while omitting `name` updates the active card in place (updates forbid non-empty `text` or `title`, and `@filter.llm_tool` cannot return an update `ViewResult`) |

## 8. Model Providers & Decision Service (`astrbot.api.provider` & `context.decision`)

Import: `from astrbot.api.provider import ...`

### 8.1 Provider Base Classes & Registration

| Class / Decorator | Key Methods or Fields | Introduced | Description |
| --- | --- | --- | --- |
| `AbstractProvider` | `set_model(model_name)`, `get_model() -> str`, `meta() -> ProviderMeta`, `async test() -> None` | `<=3.4.0` | Common abstract base class for all providers (defined in `astrbot.core.provider.provider`, not exported by `astrbot.api.provider`) |
| `Provider` | `async text_chat(...) -> LLMResponse`, `async text_chat_stream(...) -> AsyncGenerator[LLMResponse, None]`, `async get_models() -> list[str]`, `get_current_key() -> str`, `get_keys() -> list[str]`, `set_key(key: str)`, `async pop_record(context)` | `<=3.4.0` | Chat LLM provider (tool parameter is `func_tool=`; `text_chat_stream` yields `is_chunk=True` deltas followed by one final `is_chunk=False` full response—extract `completion_text` immediately per chunk; prefer `context.llm_generate()` / `tool_loop_agent()` in regular plugins) |
| `TTSProvider` | `async get_audio(text: str) -> str`, `support_stream() -> bool`, `async get_audio_stream(text_queue, audio_queue) -> None`, `async test()` | `<=3.5.0` | Text-to-Speech provider (`get_audio` returns local audio file path; `get_audio_stream` expects a `None` sentinel on `text_queue` and yields `bytes` or `(type, bytes)` until `None` on `audio_queue`) |
| `STTProvider` | `async get_text(audio_url: str) -> str`, `async test()` | `<=3.5.0` | Speech-to-Text provider (accepts local path or audio URL, returns transcript) |
| `EmbeddingProvider` | `async get_embedding(text: str) -> list[float]`, `async get_embeddings(text: list[str]) -> list[list[float]]`, `async get_embeddings_batch(texts, batch_size=16, tasks_limit=3, max_retries=3, progress_callback=None)`, `get_dim() -> int`, `async test()` | `3.5.12` | Text embedding vector provider (`progress_callback` must be `async def cb(done, total)`; fetch via `get_all_embedding_providers()` or `get_provider_by_id()`) |
| `RerankProvider` | `async rerank(query: str, documents: list[str], top_n: int \| None=None) -> list[RerankResult]`, `async test()` | `4.0.0` | Document reranker provider (fetch via `context.get_all_rerank_providers()` (`>=4.30.4`) or `context.get_provider_by_id()`; `RerankResult` lives in `astrbot.core.provider.entities` with `index` and `relevance_score`) |
| `DecisionProvider` | `async ask(questions: Mapping[str, DecisionQuestion], state: DecisionState \| None=None, *, request_max_retries: int=0) -> Mapping[str, DecisionAnswer]`, `async test()` | `4.29.4` | Low-latency structured decision provider (call via `context.decision` in regular plugins) |
| `ProviderType` | `CHAT_COMPLETION` / `SPEECH_TO_TEXT` / `TEXT_TO_SPEECH` / `EMBEDDING` / `RERANK` / `DECISION` | `<=3.5.0` | Enum identifying provider categories |
| `ProviderMetaData` | `desc`, `cls_type`, `default_config_tmpl`, `provider_display_name` | `<=3.4.0` | Registration metadata for custom provider adapters |
| `@register_provider_adapter` | `register_provider_adapter(provider_type_name, desc, provider_type=ProviderType.CHAT_COMPLETION, default_config_tmpl=None, provider_display_name=None)` | `<=3.5.0` | Decorator for custom provider adapters (in `astrbot.core.provider.register`; `default_config_tmpl` must include `"provider_type": ProviderType.xxx.value` or the WebUI hides it; `__init__` receives `(provider_config, provider_settings)`) |

> Note: `astrbot.api.provider` also re-exports `Conversation` and `Personality` for backward compatibility.

### 8.2 Request & Response Models (`ProviderRequest` & `LLMResponse`)

| Model Class | Key Fields & Methods | Description |
| --- | --- | --- |
| `ProviderRequest` | `prompt`, `session_id`, `image_urls`, `audio_urls`, `extra_user_content_parts` (`>=4.10.3`), `func_tool`, `contexts`, `system_prompt`, `conversation`, `tool_calls_result`, `model`; methods `append_tool_calls_result()`, `async assemble_context()` | Mutable request payload passed to `@filter.on_llm_request` hooks |
| `LLMResponse` | `role`, `completion_text` (read/write property), `result_chain: MessageChain \| None`, `tools_call_name`, `tools_call_args`, `tools_call_ids`, `tools_call_extra_content`, `reasoning_content`, `reasoning_signature`, `raw_completion`, `is_chunk`, `id`, `usage`, `context_token_usage` | Unified response returned by `llm_generate()` / `tool_loop_agent()` and passed to `@filter.on_llm_response` |

### 8.3 Decision Service & Models (`context.decision`)

Access: `self.context.decision`; models imported from `astrbot.api.provider` (introduced in `4.29.4`)

#### `DecisionService` Methods

| Method Signature | Introduced | Description |
| --- | --- | --- |
| `async yes_no(self, question: str, *, state: DecisionState \| None=None, threshold: float=0.5, provider_id: str \| None=None, default: bool \| None=None) -> bool` | `4.29.4` | Performs a thresholded boolean decision (`default` catches `DecisionError` only, not argument `ValueError`) |
| `async choose(self, question: str, criteria: Mapping[str, str] \| Sequence[str], *, state: DecisionState \| None=None, provider_id: str \| None=None) -> DecisionChoiceAnswer` | `4.29.4` | Picks the best option from fixed candidates and returns the probability distribution |
| `async ask(self, questions: Mapping[str, DecisionQuestion], state: DecisionState \| None=None, *, provider_id: str \| None=None) -> Mapping[str, DecisionAnswer]` | `4.29.4` | Evaluates multiple structured questions (Choice / Boolean / Score) in a single call |

#### Decision Question, Answer & State Types

| Type | Fields / Definition | Description |
| --- | --- | --- |
| `DecisionChoiceQuestion` | `instructions: str`, `criteria: Mapping[str, str]` | Multiple-choice question over fixed options |
| `DecisionBooleanQuestion` | `instructions: str`, `criteria: Mapping[str, str] \| None` | Probability question for a boolean statement (custom `criteria` keys must be a subset of `{"true", "false"}`) |
| `DecisionScoreQuestion` | `instructions: str`, `criteria: list[str]` | Ordered-level scoring question (`criteria` must be a `list[str]` of 2–10 items, not a `tuple`) |
| `DecisionQuestion` | `DecisionChoiceQuestion \| DecisionBooleanQuestion \| DecisionScoreQuestion` | Union alias for decision questions |
| `DecisionChoiceAnswer` | `choice: str`, `probability: float`, `probabilities: Mapping[str, float]`, `confidence: float` | Normalized choice answer |
| `DecisionBooleanAnswer` | `probability: float` | Probability of the statement being true (`0.0`–`1.0`) |
| `DecisionScoreAnswer` | `score: float`, `legend: Mapping[str, str]`, `probabilities: Mapping[str, float]`, `confidence: float` | Normalized score answer (`legend` and `probabilities` keys are stringified indices `"0"`, `"1"`, ...) |
| `DecisionAnswer` | `DecisionChoiceAnswer \| DecisionBooleanAnswer \| DecisionScoreAnswer` | Union alias for decision answers |
| `DecisionState` | `str \| list[Any] \| dict[str, Any]` | Context state payload passed to decision models |
| `DecisionError` | `Exception` subclass | Raised when a decision provider is unavailable or returns an invalid answer |

## 9. Programmatic Agent, Tools & Message Segments (`astrbot.api.agents`, All 74 Exports)

Import: `from astrbot.api.agents import ...` (consolidated public module since `4.30.0`)

### 9.1 `AgentService`, `AgentRun` & `AgentSessionStatus`

| Class / Method Signature | Introduced | Description |
| --- | --- | --- |
| `AgentService.async run_turn(self, *, umo: str, input_message: Sequence[InputComponent], send_to_user: bool=True, source_event: AstrMessageEvent \| None=None, conversation_id: str \| None=None, metadata: dict[str, JsonValue] \| None=None, session_id: str \| None=None) -> AgentRun` | `4.30.0` | Programmatically submits an Agent turn with managed session locking and history (the built-in `astrbot` runtime hardcodes `streaming=False`, so `TextDelta`/`ReasoningDelta` never fire—consume `MessageCompleted`, `OutputReady`, or `result.text`; `session_id` is deprecated) |
| `AgentService.register_runtime(self, name: str, runtime: AgentRuntime) -> None` | `4.30.0` | Registers a custom `AgentRuntime` (raises `ValueError` on duplicate names and has no unregister API—guard on hot-reload; routed via `config["agent"]["runtime"]`) |
| `AgentRun.id` (`@property -> str`) | `4.30.0` | Unique runtime turn ID |
| `AgentRun.done` (`@property -> bool`) | `4.30.0` | Whether execution and core outputs have settled |
| `AgentRun.async get_session(self) -> AgentSessionStatus` | `4.30.0` | Asynchronously samples the owning Agent session status |
| `AgentRun.async result(self) -> TurnResult` | `4.30.0` | Awaits turn settlement and persistence, returning `TurnResult` |
| `AgentRun.async events(self) -> AsyncIterator[RuntimeEvent]` | `4.30.0` | Subscribes to the replayable `RuntimeEvent` stream (built-in runtime emits `turn.started`, `message.completed`, `output.ready`, `tool.*`, `turn.finished`) |
| `AgentRun.async cancel(self) -> None` | `4.30.0` | Cancels the active turn while keeping the session open |
| `AgentRun.async follow_up(self, *, input_message: Sequence[InputComponent], send_to_user: bool \| None=None) -> AgentRun` | `4.30.0` | Enqueues a follow-up turn in the same session |
| `AgentRun.async steer(self, *, input_message: Sequence[InputComponent]) -> InputReceipt \| None` | `4.30.0` | Injects mid-turn steering input (returns `None` if the turn is still queued) |
| `AgentSessionStatus` | Fields `ref: AgentSessionRef`, `state: SessionState`, `pending_turn_count: int`, `active_turn_id: str \| None` | Session status snapshot returned by `AgentRun.get_session()` |

> Note: `AgentService.close()` is an internal shutdown hook and should not be called by plugins.

### 9.2 Input Components, Output Components & Media References

| Symbol | Fields / Signature | Description |
| --- | --- | --- |
| `InputComponent` | `PlainInput \| ImageInput \| FileInput` | Union type accepted by `run_turn()`, `follow_up()`, and `steer()` |
| `PlainInput` | `type='plain'`, `text: str` | Plain text input component |
| `ImageInput` | `type='image'`, `path: str \| None`, `url: str \| None`, `text: str \| None` | Image input component (specify either `path` or `url`) |
| `FileInput` | `type='file'`, `path: str \| None`, `url: str \| None`, `text: str \| None` | File attachment input component (specify either `path` or `url`) |
| `OutputComponent` | `PlainOutput \| ReasoningOutput \| ImageOutput \| FileOutput \| AudioOutput \| VideoOutput \| ExtensionOutput` | Union type emitted in `TurnResult.content` and `OutputReady.content` |
| `PlainOutput` | `type='plain'`, `text: str` | Plain text output segment |
| `ReasoningOutput` | `type='reasoning'`, `text: str \| None`, `redacted: bool` | Model reasoning / thinking output segment |
| `ImageOutput` | `type='image'`, `source: MediaReference` | Image output segment |
| `FileOutput` | `type='file'`, `source: MediaReference`, `name: str \| None` | File output segment |
| `AudioOutput` | `type='audio'`, `source: MediaReference` | Audio output segment |
| `VideoOutput` | `type='video'`, `source: MediaReference` | Video output segment |
| `ExtensionOutput` | `type='extension'`, `namespace: str`, `name: str`, `value: JsonValue` | Plugin/runtime custom extension output segment |
| `MediaReference` | `PathMedia \| URLMedia \| InlineMedia` | Union type for media output sources |
| `PathMedia` | `kind='path'`, `path: str`, `mime_type: str \| None` | Local filesystem media reference |
| `URLMedia` | `kind='url'`, `url: str`, `mime_type: str \| None` | Remote URL media reference |
| `InlineMedia` | `kind='inline'`, `data: str`, `mime_type: str` | Inline Base64-encoded media reference |
| `chain_from_content` | `chain_from_content(content: Sequence[OutputComponent]) -> MessageChain` | Converts output components to a `MessageChain` (note: converts `ReasoningOutput` into `Plain` text—pass `OutputReady.content` instead of `result.content` to avoid leaking reasoning) |

### 9.3 Tools, Executors & Execution Context

| Symbol | Key Fields & Methods | Description |
| --- | --- | --- |
| `FunctionTool` | Fields `name`, `description`, `parameters` (JSON Schema), `handler`, `active`, `is_background_task`, `execution_timeout`; method `async call(context: ContextWrapper[TContext], **kwargs) -> ToolExecResult` (`call()` since `4.5.2`) | Base class for class-based LLM tools (register via `context.add_llm_tools()`) |
| `ToolSet` | Field `tools: list[FunctionTool]`; methods `empty()`, `add_tool()`, `remove_tool()`, `get_tool()`, `names()`, `merge(other)`, `get_light_tool_set()`, `get_param_only_tool_set()`, `openai_schema()`, `anthropic_schema()`, `google_schema()` | Tool collection passed to `llm_generate` / `tool_loop_agent` |
| `ToolExecResult` | `str \| mcp.types.CallToolResult` | Return type alias for `FunctionTool.call()` |
| `BaseFunctionToolExecutor` | `execute(cls, tool: FunctionTool, run_context: ContextWrapper, **tool_args) -> AsyncGenerator` | Base class for custom tool execution pipelines |
| `ContextWrapper` | `context: TContext`, `messages: list[Message]`, `tool_call_timeout: int`, `run_end_reason`, `run_error`, `tools: ToolSet \| None` | Wrapper passed to `FunctionTool.call()` and `@filter.on_agent_begin`/`on_agent_done` |
| `AstrAgentContext` | `context: Context`, `event: AstrMessageEvent`, `extra: dict[str, str]`, `permissions: AgentPermissions \| None`, `plugin_tools: ToolSet \| None`, `plugin_skills: list[SkillInfo] \| None`, `agent_session: AgentSessionRef \| None`, `send_to_user: bool` | Built-in AstrBot agent context payload (`run_context.context`) |
| `AgentContextWrapper` | Alias for `ContextWrapper[AstrAgentContext]` | Strongly typed `ContextWrapper` for the built-in agent |
| `AgentRole` | `MEMBER='member'` / `ADMIN='admin'` | Caller authorization role enum |
| `AgentPermissions` | Field `role: AgentRole`; `@classmethod from_event(event)`, `@property is_admin -> bool` | Per-input authorization snapshot (never shared across callers) |
| `Conversation` | `platform_id`, `user_id`, `cid`, `history`, `title`, `persona_id`, `created_at`, `updated_at`, `token_usage` | Conversation data model (also exported by `astrbot.api.provider`) |

### 9.4 Conversation Message Segments & Content Parts

| Symbol | Key Fields & Methods | Description |
| --- | --- | --- |
| `Message` | `role: Literal['system', 'user', 'assistant', 'tool']`, `content: str \| list[ContentPart] \| None`, `tool_calls`, `tool_call_id` | Generic conversation message model |
| `SystemMessageSegment` | `role='system'`, `content` | System prompt message segment |
| `UserMessageSegment` | `role='user'`, `content` | User message segment (commonly used with `add_message_pair()` or `contexts`) |
| `AssistantMessageSegment` | `role='assistant'`, `content`, `tool_calls` | Assistant reply message segment |
| `ToolCallMessageSegment` | `role='tool'`, `content`, `tool_call_id` | Tool result message segment |
| `ContentPart` | `type`; methods `mark_as_temp()` (`>=4.24.2`, keeps the part ephemeral for the current turn only), `model_dump_for_context()` | Base class for multimodal content parts |
| `TextPart` | `type='text'`, `text: str` | Text content part (chain `.mark_as_temp()` for ephemeral prompt injection) |
| `ThinkPart` | `type='think'`, `think: str`, `encrypted: str \| None`; method `merge_in_place()` | Model reasoning / chain-of-thought content part |
| `ImageURLPart` | `type='image_url'`, `image_url: ImageURL` (`url` / `id` / `tool_result_index`) | Image content part |
| `AudioURLPart` | `type='audio_url'`, `audio_url: AudioURL` (`url`) | Audio content part |
| `ToolCall` | `type='function'`, `id: str`, `function: FunctionBody`, `extra_content` | Assistant-requested function call record |
| `ToolCallPart` | `arguments_part: str \| None` | Streaming tool-call argument delta fragment |

### 9.5 Runtime Events, Usage Metrics & Custom `AgentRuntime` Interfaces

#### Runtime Events & Payloads (`AgentRun.events()`)

| Symbol | `type` / Key Fields | Description |
| --- | --- | --- |
| `RuntimeEvent` | `event_id`, `session: AgentSessionRef`, `turn_id`, `created_at`, `payload: RuntimeEventPayload`; property `type -> str` | Envelope yielded by `AgentRun.events()` |
| `RuntimeEventPayload` / `RunnerEventPayload` | Event payload union aliases | `RuntimeEventPayload` covers all 14 runtime event payloads; `RunnerEventPayload` is the 10-item lower-level runner subset |
| `TurnStarted` | `type='turn.started'` | The turn acquired its serial session slot and started executing |
| `TurnPrepared` | `type='turn.prepared'`, `user_prompt`, `model`, `provider_id`, `persona_id`, `tool_names`, `streaming` | Pre-execution presentation metadata (excludes sensitive system prompt) |
| `TextDelta` | `type='text.delta'`, `message_id`, `part_index`, `text` | Incremental assistant text chunk |
| `ReasoningDelta` | `type='reasoning.delta'`, `message_id`, `part_index`, `text` | Incremental reasoning / thinking chunk |
| `MessageCompleted` | `type='message.completed'`, `message_id`, `content`, `status` | Authoritative complete assistant message snapshot replacing prior deltas |
| `OutputReady` | `type='output.ready'`, `target_umo`, `source` (`'tool'` \| `'reply'`), `content` | User-facing output ready for delivery (convert with `chain_from_content()`) |
| `RequestStarted` | `type='request.started'`, `request_id`, `provider_id`, `model`, `streaming`, `scope` | Single provider method invocation started |
| `RequestFinished` | `type='request.finished'`, `request_id`, `status`, `usage`, `error`, `duration_ms` | Single provider invocation finished with latency and usage |
| `ToolStarted` | `type='tool.started'`, `execution_id`, `call_id`, `name`, `arguments` | Tool execution started after validation and plugin hooks |
| `ToolProgress` | `type='tool.progress'`, `execution_id`, `mode` (`'append'` \| `'replace'`), `content` | Intermediate progress output preview from a running tool |
| `ToolFinished` | `type='tool.finished'`, `execution_id`, `call_id`, `status`, `content`, `structured_result`, `error`, `exit_code` | Tool execution completed |
| `ToolRejected` | `type='tool.rejected'`, `call_id`, `name`, `arguments`, `content`, `error` | Tool call rejected before executor entry (e.g. authorization or schema failure) |
| `UsageUpdated` | `type='usage.updated'`, `usage: TurnUsage`, `metrics: ExecutionMetrics` | Updated cumulative turn usage and execution metrics |
| `TurnFinished` | `type='turn.finished'`, `result: TurnResult` | Terminal turn event (always the final item in the stream) |

#### Terminal Results, Metrics & Custom Runtime Contracts

| Symbol | Key Fields & Methods | Description |
| --- | --- | --- |
| `TurnStatus` | `COMPLETED='completed'` / `CANCELLED='cancelled'` / `FAILED='failed'` | Terminal status enum |
| `TurnResult` | `status: TurnStatus`, `content: tuple[OutputComponent, ...]`, `error: RuntimeErrorInfo \| None`, `reason: str`, `usage: TurnUsage`, `metrics: ExecutionMetrics`; property `text -> str` | Final result returned by `await run.result()` (`result.text` extracts plain reply text) |
| `RuntimeErrorInfo` | `code: str`, `message: str` | Stable error code and message without raw exception objects |
| `RuntimeTokenUsage` | `input_tokens`, `output_tokens`, `cached_input_tokens`; property `total_tokens` | Token count snapshot (`None` remains distinct from `0`) |
| `ContextUsage` | `tokens: int \| None`, `limit: int \| None` | Current context window occupancy and limit |
| `TurnUsage` | `tokens: RuntimeTokenUsage`, `source`, `complete: bool`, `context: ContextUsage` | Authoritative cumulative token usage for a turn |
| `ExecutionMetrics` | `duration_ms`, `first_token_ms`, `steps` | Observed wall-clock duration, TTFT, and actual model/tool steps |
| `AgentConfig` / `StoredAgentConfig` | `runtime`, `config` (`StoredAgentConfig` adds `config_id`, `name`, `description`, `enabled`) | Runtime selection and configuration models |
| `AgentSessionRef` | `runtime: str`, `session_id: str` | Persistent runtime session address decoupled from UMO |
| `SessionState` | `IDLE='idle'` / `QUEUED='queued'` / `RUNNING='running'` / `CLOSED='closed'` | Observable execution state of a runtime session |
| `InputReceipt` | `done() -> bool`, `resolve(consumed: bool)` | Cancellation-safe receipt confirming whether `steer()` input was durably consumed |
| `AgentTurn` | Properties `done`, `cancellation_requested`; methods `emit(payload)`, `async events()`, `async result()`, `request_stop()`, `async cancel()`, `async follow_up(input)`, `steer(input)` | Low-level execution handle used when implementing a custom `AgentRuntime` |
| `AgentSession` | Field `runtime_name`; properties `closed`, `pending_turn_count`, `state`; required overrides: `async execute_turn(turn)` and `async history()`; also `run_turn()` / `cancel_turn()` / `request_stop_turn()` / `steer_turn()` / `wait_for_idle()` / `close()` | Abstract serial session base class for custom `AgentRuntime` implementations (`run_turn()` automatically emits `TurnStarted`, `OutputReady(source="reply")`, and `TurnFinished`—**never emit `TurnFinished` manually in `execute_turn()`** or `RuntimeError` is raised) |
| `AgentRuntime` | Required overrides: `async open_session(umo, *, session_id=None, options=None, input=None)` (`AgentInput` lives in `astrbot.core.agent.runtime`) and `async close()`; optional `normalize_config()` / `referenced_config_ids()` / `active_turn(umo)` | Top-level abstract base class for custom Agent runtimes registered via `context.agent.register_runtime()` |

## 10. Built-in `Context` Managers (Per-Method Reference)

> Only plugin-callable public methods are listed below. Internal framework lifecycle methods (`initialize()`, `start()`, `shutdown()`, `terminate()`, `load_kbs()`, `sync_from_db()`) are managed by AstrBot core and should not be called by plugins.

### 10.1 `context.conversations` (`ConversationManager`, alias `conversation_manager`)

| Method Signature | Status | Description |
| --- | --- | --- |
| `async new_conversation(self, unified_msg_origin: str, platform_id: str \| None=None, content: list[dict] \| None=None, title: str \| None=None, persona_id: str \| None=None) -> str` | Recommended | Creates a new conversation for the UMO, switches to it, and returns the new `cid` |
| `async switch_conversation(self, unified_msg_origin: str, conversation_id: str) -> None` | Recommended | Switches the active conversation for a UMO |
| `async get_curr_conversation_id(self, unified_msg_origin: str) -> str \| None` | Recommended | Returns the active `cid` for a UMO (`None` if none exists) |
| `async get_conversation(self, unified_msg_origin: str, conversation_id: str, create_if_not_exists: bool=False) -> Conversation \| None` | Recommended | Fetches a conversation by UMO and `cid` (optionally creating it) |
| `async get_conversations(self, unified_msg_origin: str \| None=None, platform_id: str \| None=None) -> list[Conversation]` | Recommended | Lists conversations filtered by UMO or `platform_id` |
| `async get_filtered_conversations(self, page: int=1, page_size: int=20, platform_ids: list[str] \| None=None, search_query: str='', include_history: bool=True, **kwargs) -> tuple[list[Conversation], int]` | Recommended | Paginated conversation search returning `(conversations, total_count)` |
| `async update_conversation(self, unified_msg_origin: str, conversation_id: str \| None=None, history: list[dict] \| None=None, title: str \| None=None, persona_id: str \| None=None, token_usage: int \| None=None) -> None` | Recommended | Updates conversation history, title, bound persona, or token usage |
| `async delete_conversation(self, unified_msg_origin: str, conversation_id: str \| None=None) -> None` | Recommended | Deletes the specified conversation (or the active one if `conversation_id` is omitted) |
| `async delete_conversations_by_user_id(self, unified_msg_origin: str) -> None` | Recommended | Deletes all conversations belonging to a UMO |
| `async add_message_pair(self, cid: str, user_message: UserMessageSegment \| dict, assistant_message: AssistantMessageSegment \| dict) -> None` | Recommended | Atomically appends a user + assistant message pair to a conversation |
| `async append_message(self, content: str \| list[ContentPart \| dict], *, cid: str, message_id: str \| None=None) -> str` | Recommended (`>=4.30.0`) | Appends a message event to an event-sourced conversation, returning the event ID |
| `async append_plugin_event(self, event_type: str, data: dict, *, cid: str, event_id: str \| None=None) -> str` | Recommended (`>=4.30.0`) | Records a custom plugin event (`event_type` must be non-empty ASCII `[A-Za-z0-9_.-]`, automatically prefixed with `"plugin."`), returning the event ID |
| `async fork_conversation(self, unified_msg_origin: str, source_event_id: str) -> str` | Recommended (`>=4.30.0`) | Forks a new conversation from a context event node (use the return value of `append_message()` or `conv.revision.leaf_event_id`, not a plugin event ID); does not auto-switch active conversation |
| `async create_event_writer(self, conversation_id: str, *, unified_msg_origin: str \| None=None, expected_revision=None, snapshot=None, link_display: bool=True) -> ConversationEventWriter` | Recommended (`>=4.30.0`) | Opens a transactional event writer (pass `conv.revision` as `expected_revision` for optimistic locking; conflicts raise `astrbot.core.db.conversation.ConversationConflictError`) |
| `async get_human_readable_context(self, unified_msg_origin: str, conversation_id: str, page: int=1, page_size: int=10) -> tuple[list[str], int]` | Recommended | Exports paginated human-readable lines and **total page count** (rounds ordered newest-first; trailing unpaired user messages and system/tool messages are omitted) |
| `register_on_session_deleted(self, callback: Callable[[str], Awaitable[None]]) -> None` | Recommended | Registers an async cleanup callback (**only invoked by `delete_conversations_by_user_id()`, NOT single `delete_conversation()`**; no unregister method) |
| `to_legacy_conversation(self, record: ConversationData, include_history: bool=True) -> Conversation` | Compatibility | Projects an event-sourced `ConversationData` record into the legacy `Conversation` model |
| `async update_conversation_title(...)` / `async update_conversation_persona_id(...)` | Deprecated | Use `await update_conversation(..., title=..., persona_id=...)` instead |

### 10.2 `context.persona_manager` (`PersonaManager`, introduced in `4.0.0`)

> All CRUD methods are async (must be `await`ed). `get_persona()` raises `ValueError` when the persona does not exist (never returns `None`).

| Method Signature | Description |
| --- | --- |
| `async get_persona(self, persona_id: str) -> Persona` | Fetches a persona by ID; raises `ValueError` if not found |
| `async get_all_personas(self) -> list[Persona]` | Lists all personas |
| `async create_persona(self, persona_id: str, system_prompt: str, begin_dialogs: list[str] \| None=None, tools: list[str \| dict] \| None=None, skills: list[str \| dict] \| None=None, custom_error_message: str \| None=None, folder_id: str \| None=None, sort_order: int=0) -> Persona` | Creates a persona (`"default"` is reserved and cannot be created or deleted; `tools`/`skills` accept flat names or scoped source selection dicts) |
| `async update_persona(self, persona_id: str, system_prompt=None, begin_dialogs=None, tools=NOT_GIVEN, skills=NOT_GIVEN, custom_error_message=NOT_GIVEN) -> Persona` | Updates a persona (explicitly passing `None` for `tools`/`skills`/`custom_error_message` clears the column; omit them to keep existing values) |
| `async delete_persona(self, persona_id: str) -> None` | Deletes a persona (raises `ValueError` for reserved `"default"`) |
| `get_persona_v3_by_id(self, persona_id: str \| None) -> Personality \| None` | Synchronously fetches a cached v3-compatible `Personality` (`TypedDict`, subscript access; `None` if absent) |
| `async get_default_persona_v3(self, umo: str \| MessageSession \| None=None) -> Personality` | Resolves the effective default `Personality` for a UMO or globally |
| `async resolve_selected_persona(self, *, umo: str \| MessageSession, platform_name: str) -> tuple[str \| None, Personality \| None, bool]` | Resolves the effective persona, returning `(persona_id, personality, use_webchat_special_default)` (WebChat default returns `("_chatui_default_", None, True)`; disabled persona returns `("[%None]", None, False)`) |
| `get_v3_persona_data(self) -> tuple[list[dict], list[Personality], Personality]` | Synchronously returns v3 persona dicts, `Personality` list, and default persona |
| `async get_personas_by_folder(self, folder_id: str \| None=None) -> list[Persona]` | Lists personas in a folder (`None` for root) |
| `async move_persona_to_folder(self, persona_id: str, folder_id: str \| None) -> Persona \| None` | Moves a persona into a target folder (`folder_id` is `PersonaFolder.folder_id` UUID string, not integer `id`) |
| `async create_folder(self, name: str, parent_id: str \| None=None, description: str \| None=None, sort_order: int=0) -> PersonaFolder` | Creates a persona folder (returns `PersonaFolder` identified by `folder_id`) |
| `async get_folder(self, folder_id: str) -> PersonaFolder \| None` | Fetches a single folder |
| `async get_folders(self, parent_id: str \| None=None) -> list[PersonaFolder]` | Lists direct child folders (`parent_id=None` returns root folders only) |
| `async get_all_folders(self) -> list[PersonaFolder]` | Lists all persona folders |
| `async update_folder(self, folder_id: str, name=None, parent_id=NOT_GIVEN, description=NOT_GIVEN, sort_order=None) -> PersonaFolder \| None` | Updates folder (`parent_id=None` / `description=None` clears the field; omit to preserve) |
| `async delete_folder(self, folder_id: str) -> None` | Deletes a folder (moves direct personas and child folders back to root rather than deleting them) |
| `async batch_update_sort_order(self, items: list[dict]) -> None` | Batch-updates sort order (`{"id": str, "type": "persona" \| "folder", "sort_order": int}` per item) |
| `async get_folder_tree(self) -> list[dict]` | Returns nested folder tree nodes (`folder_id`, `name`, `parent_id`, `description`, `sort_order`, `children`) |

### 10.3 `context.kb_manager` (`KnowledgeBaseManager`) & `KBHelper` (introduced in `4.5.0`)

#### `KnowledgeBaseManager` Methods

| Method Signature | Description |
| --- | --- |
| `async create_kb(self, kb_name: str, description=None, emoji=None, embedding_provider_id=None, rerank_provider_id=None, chunk_size=None, chunk_overlap=None, top_k_dense=None, top_k_sparse=None, top_m_final=None) -> KBHelper` | Creates a knowledge base and initializes its vector store (**`embedding_provider_id` is required**—`None` raises `ValueError`) |
| `async get_kb(self, kb_id: str) -> KBHelper \| None` | Looks up a knowledge base helper by `kb_id` |
| `async get_kb_by_name(self, kb_name: str) -> KBHelper \| None` | Looks up a knowledge base helper by name |
| `async list_kbs(self) -> list[KnowledgeBase]` | Lists metadata for all knowledge bases |
| `async update_kb(self, kb_id: str, kb_name: str, ...) -> KBHelper \| None` | Updates KB settings (**omitting `rerank_provider_id` overwrites it with `None`**, clearing any existing reranker) |
| `async delete_kb(self, kb_id: str) -> bool` | Deletes a knowledge base along with all documents and vector indexes |
| `async retrieve(self, query: str, kb_names: list[str], top_k_fusion: int=20, top_m_final: int=5, locale: str \| None=None) -> dict \| None` | Hybrid retrieval across KBs (`kb_names` matches name first, then `kb_id`): returns `{}` if no KB matches, `None` on zero hits, raises `ValueError` if all matched KBs have `init_error`, or returns `{"context_text": str, "results": [{"chunk_id", "doc_id", "kb_id", "kb_name", "doc_name", "chunk_index", "content", "score", "char_count"}]}` |
| `async upload_from_url(self, kb_id: str, url: str, chunk_size: int=512, chunk_overlap: int=50, batch_size: int=32, tasks_limit: int=3, max_retries: int=3, progress_callback=None) -> KBDocument` | Fetches a URL and ingests it into the target KB (requires `provider_settings.websearch_tavily_key` in global config, or raises `ValueError`) |

#### `KBHelper` Instance Methods (returned by `create_kb` / `get_kb` / `get_kb_by_name`)

| Method / Attribute Signature | Description |
| --- | --- |
| `kb` / `vec_db` / `init_error` (attributes) | `KnowledgeBase` metadata, underlying `FaissVecDB`, and initialization error (check `helper.init_error is None` before querying/mutating chunks) |
| `async upload_document(self, file_name: str, file_content: bytes \| None, file_type: str, chunk_size: int=512, chunk_overlap: int=50, batch_size: int=32, tasks_limit: int=3, max_retries: int=3, progress_callback=None, pre_chunked_text: list[str] \| None=None) -> KBDocument` | Ingests bytes or `pre_chunked_text` (`file_content=None` allowed with `pre_chunked_text`); `file_type` must be a **lowercase extension without a leading dot** (`"md"`, `"txt"`, `"pdf"`, `"docx"`, `"xlsx"`, etc.) matching `file_name`'s suffix; `progress_callback` must be `async def cb(stage, current, total)` |
| `async upload_from_url(self, url: str, chunk_size: int=512, chunk_overlap: int=50, ..., enable_cleaning: bool=False, cleaning_provider_id: str \| None=None) -> KBDocument` | Fetches and ingests a webpage URL with optional LLM text cleaning |
| `async list_documents(self, offset: int=0, limit: int=100, search: str \| None=None) -> list[KBDocument]` | Paginated document listing with optional name search |
| `async count_documents(self, search: str \| None=None) -> int` | Counts documents in this knowledge base |
| `async get_document(self, doc_id: str) -> KBDocument \| None` | Fetches metadata for a single document |
| `async delete_document(self, doc_id: str) -> None` | Deletes a document along with all chunks and vectors |
| `async get_chunks_by_doc_id(self, doc_id: str, offset: int=0, limit: int=100) -> list[dict]` | Paginated retrieval of all text chunks and metadata for a document |
| `async get_chunk_count_by_doc_id(self, doc_id: str) -> int` | Counts chunks belonging to a document |
| `async delete_chunk(self, chunk_id: str, doc_id: str) -> None` | Deletes a single chunk and its vector entry |
| `async refresh_kb(self) -> None` / `async refresh_document(self, doc_id: str) -> None` | Resynchronizes metadata counts for the KB or a single document |
| `async get_ep(self) -> EmbeddingProvider` / `async get_rp(self) -> RerankProvider \| None` | Returns the configured embedding and optional rerank provider for this KB |
| `async delete_vec_db(self) -> None` | Removes the local vector database files for this KB |

### 10.4 `context.cron_manager` (`CronJobManager`, introduced in `4.14.0`)

| Method Signature | Description |
| --- | --- |
| `async add_basic_job(self, *, name: str, cron_expression: str, handler: Callable[..., Any \| Awaitable[Any]], description: str \| None=None, timezone: str \| None=None, payload: dict \| None=None, enabled: bool=True, persistent: bool=False) -> CronJob` | Schedules a sync or async Python callback unpacked as `handler(**payload)` on a 5-field crontab (in-memory handlers do not survive restarts—delete them in `terminate()`) |
| `async add_active_job(self, *, name: str, cron_expression: str \| None, payload: dict, description: str \| None=None, timezone: str \| None=None, enabled: bool=True, persistent: bool=True, run_once: bool=False, run_at: datetime \| None=None) -> CronJob` | Schedules a persistent proactive job (**`payload` must include `"session": umo_str`**, optional `"note"` / `"origin"` / `"sender_id"` / `"allow_admin_role"`; one-shot jobs require `run_once=True`, `cron_expression=None`, and `run_at=datetime(...)`, and auto-delete after firing) |
| `async update_job(self, job_id: str, **kwargs) -> CronJob \| None` | Updates an existing job (`name`/`cron_expression`/`timezone`/`payload`/`description`/`enabled`/`persistent`/`run_once`/`status`/`next_run_time`/`last_run_at`/`last_error`; **`run_at` is not accepted**—update `payload["run_at"]` instead) |
| `async delete_job(self, job_id: str) -> None` | Stops and deletes a scheduled job (`job_id` is `CronJob.job_id` UUID) |
| `async list_jobs(self, job_type: str \| None=None) -> list[CronJob]` | Lists scheduled jobs (`job_type`: `"basic"`, `"active_agent"`, or `None`) |
| `get_next_run_time(self, job_id: str) -> datetime \| None` | Returns the live next scheduled execution timestamp (use this right after creation rather than `job.next_run_time`) |
| `async run_job_now(self, job_id: str) -> None` | Immediately triggers a job out-of-band (ignores `enabled` and does not delete `run_once` jobs) |

### 10.5 `context.message_history_manager` (`PlatformMessageHistoryManager`, introduced in `4.0.0`)

| Method Signature | Description |
| --- | --- |
| `async insert(self, platform_id: str, user_id: str, content: dict, sender_id: str \| None=None, sender_name: str \| None=None, turn_id: str \| None=None, max_messages: int \| None=None) -> PlatformMessageHistory` | Inserts a raw chat history entry (group chats key `user_id` by `event.unified_msg_origin`, WebChat by `session_id`; `content` shape is `{"type": "user" \| "bot", "message": [...]}`) |
| `async insert_message_chain(self, platform_id: str, user_id: str, message_chain: MessageChain, role: str, sender_id: str \| None=None, sender_name: str \| None=None, max_messages: int \| None=None) -> PlatformMessageHistory \| None` | Serializes and persists a `MessageChain` (`>=4.27.0`; `role` must be `"user"` or `"bot"`, not `"assistant"`) |
| `async get(self, platform_id: str, user_id: str, page: int=1, page_size: int=200) -> list[PlatformMessageHistory]` | Queries paginated chat history (returns the newest page ordered oldest-to-newest) |
| `async count(self, platform_id: str, user_id: str) -> int` | Counts stored chat history rows for a session (`>=4.29.0`) |
| `async update(self, message_id: int, content: dict \| None=None, turn_id: str \| None=None) -> None` | Updates stored content or `turn_id` for a history entry |
| `async delete(self, platform_id: str, user_id: str, offset_sec: int=86400) -> None` | **Window direction warning**: deletes rows **within the last `offset_sec` seconds** (`created_at >= now - offset_sec`), NOT rows older than `offset_sec`; pass a large value (e.g. `99999999`) to clear all |
| `async delete_by_id(self, message_id: int) -> None` | Deletes a single history row by primary key ID |

### 10.6 `context.get_llm_tool_manager()` (`FunctionToolManager`)

> Note: Starting in AstrBot `v4.30.0`, MCP tools use the unified `mcp__<server>__<tool>` naming convention when queried, toggled, or matched in `@filter.on_using_llm_tool`.

| Method / Attribute Signature | Description |
| --- | --- |
| `get_func(self, name: str) -> FunctionTool \| None` | Finds a registered function tool by name (prefers active match, falls back to inactive match—check `tool.active`) |
| `get_full_tool_set(self) -> ToolSet` | Returns a permission-guarded `ToolSet` of all registered plugin and MCP tools (**includes `active=False` tools**—filter `ToolSet([t for t in ... if t.active])` before passing to `llm_generate`/`tool_loop_agent`) |
| `get_registered_tools(self) -> list[FunctionTool]` | Returns all registered tools before model-name deduplication |
| `empty(self) -> bool` | Checks whether no tools are registered |
| `get_func_desc_openai_style(...)` / `get_func_desc_anthropic_style()` / `get_func_desc_google_genai_style()` | Exports **active** tool schemas in OpenAI, Anthropic, or Google GenAI formats |
| `mcp_server_runtime_view` (property) | Read-only `MappingProxyType[str, _MCPServerRuntime]` exposing `.name`, `.client.tools`, `.client.active`, `.client.server_errlogs` |
| `mcp_client_dict` (property) | Read-only mapping of active MCP clients |
| `async enable_mcp_server(self, name: str, config: dict, ...)` / `async disable_mcp_server(self, name: str \| None=None, timeout: float=10)` | Dynamically starts/stops MCP servers (stdio requires an allowlisted `command` plus optional `args`/`env`; remote uses `url` plus optional `transport`/`headers`/`timeout`; **calling `disable_mcp_server()` without `name` disconnects ALL MCP servers**) |
| `async test_mcp_server_connection(config: dict) -> list[str]` | Tests MCP server connectivity and returns exposed tool names |
| `load_mcp_config()` / `save_mcp_config(config: dict) -> bool` | Reads or writes `mcp_server.json` |

### 10.7 Cross-Plugin Services `context.service` & Contracts (`astrbot.api.star`, introduced in `4.30.4`)

> See [Plugin Services](./plugin-services.md) for contract authoring and lifecycle details.

| Symbol / Method Signature | Description |
| --- | --- |
| `context.service.provide(self, *registrations: tuple[type[object], object]) -> None` | Registers one or more `(ProtocolContract, implementation)` pairs (**callable only inside `Star.initialize()`**; raises `RuntimeError` elsewhere) |
| `context.service.attach(self, component: object) -> None` | Attaches a component decorated with `@requires_services(...)` (**callable only inside `Star.initialize()`**) |
| `async context.service.require(self, plugin_id: str, service_id: str, *, timeout: float=5) -> object` | Asynchronously acquires a service handle by provider `plugin_id` (`author/name`) and `service_id` (refuses to wait inside `initialize`, `terminate`, `on_plugin_loaded`, and `on_plugin_unloaded`—immediately raises `ServiceUnavailableError` if not ready) |
| `context.service.probe(self, plugin_id: str, service_id: str) -> bool` | Non-blocking check returning whether the target cross-plugin service is currently ready |
| `@service_contract(service_id: str)` | Decorates a class inheriting directly from `typing.Protocol` (public `async` methods only; sync methods/properties raise `ValueError`) |
| `@requires_services(requirements: Sequence[ServiceRequirement])` | Decorates a consumer component class (`plugin_id` must be lowercase; registry runs `delattr` on service loss, so declare class defaults `= None`; `on_services_ready`/`on_services_lost` must be `async def`) |
| `ServiceRequirement` | Frozen dataclass with fields `field: str` (cannot start with `__`), `plugin_id: str`, `service_id: str` (from `astrbot.api.star`) |
| `ServiceUnavailableError` | Raised when a requested plugin service cannot be acquired or its provider has unloaded (from `astrbot.api.star`) |

### 10.8 Other Built-in Managers

| Manager | Key Methods & Attributes | Description |
| --- | --- | --- |
| `context.html_renderer` | `async render_custom_template(tmpl_str, tmpl_data, return_url=False, options=None, endpoint=None)`, `async render_t2i(text, use_network=True, return_url=False, template_name=None, endpoint=None)` | Low-level HTML/T2I renderer (defaults to `return_url=False`, opposite of `Star.html_render()`/`text_to_image()`; use directly when overriding `endpoint` or outside a `Star`) |
| `context.platform_manager` | `get_insts() -> list[Platform]`, `get_all_stats() -> dict` (with `platforms` and `summary` keys), `async load_platform(config)`, `async reload(config)`, `async terminate_platform(platform_id)` | Manages running platform adapter instances and runtime statistics |
| `context.provider_manager` | `get_insts()`, `async get_using_provider_async(provider_type, umo=None)` (supports only `CHAT_COMPLETION`/`STT`/`TTS`/`DECISION`; `EMBEDDING`/`RERANK` raise `ValueError`), `async get_provider_by_id(provider_id)` (async), `async set_provider(provider_id, provider_type, umo=None)`, `register_provider_change_hook(hook)` (**`hook` must be sync** `(provider_id, provider_type, umo) -> None`; async hooks are never awaited); attributes `provider_insts` / `stt_provider_insts` / `tts_provider_insts` / `embedding_provider_insts` / `rerank_provider_insts` / `decision_provider_insts` | Inspects or listens to provider instances and switching events |
| `context.astrbot_config_mgr` | `get_conf(umo) -> AstrBotConfig` (no default arg; returns read-only snapshot inside handlers), `default_conf` (property), `g(umo=None, key=None, default=None)` (**`umo` is the first parameter, not `key`**; top-level keys only), `get_conf_info(umo, *, follow_route=False)`, `get_conf_list()` | Reads UMO-scoped session config profiles |

## 11. Plugin Web API & Multi-Turn Utilities (`astrbot.api.web` & `astrbot.api.util`)

### 11.1 `astrbot.api.web` (All 10 Exports, introduced in `4.26.0`)

> Used alongside `context.register_web_api(route, handler, methods, desc)`. All routes mount under `/api/v1/plugins/extensions/<route>` and require a Dashboard JWT or an OpenAPI key with `plugin` scope; only `GET`/`POST`/`PUT`/`PATCH`/`DELETE` and `<name>`/`<path:name>` path params are supported; handlers receive `(**path_params)` only (never declare a `request` parameter); registered routes are **not** auto-removed on unload/reload—clean up `self.context.registered_web_apis` in `terminate()`.

Import: `from astrbot.api.web import request, json_response, error_response, file_response, stream_response`

| Export | Attributes / Method Signature | Description |
| --- | --- | --- |
| `request` (`PluginRequestProxy` instance) | Properties `method`, `path`, `headers`, `cookies`, `content_type`, `client_host`, `path_params`, `plugin_name`, `username`, `query: PluginMultiDict[str]`; async methods `await body() -> bytes`, `await json(default=None)`, `await form() -> PluginMultiDict[str]`, `await files() -> PluginMultiDict[PluginUploadFile]` | Async-context-bound request proxy (**raises `RuntimeError` if accessed inside a `stream_response()` async generator**—read all needed `request.*` values before returning `stream_response(...)`) |
| `PluginRequest` / `PluginRequestProxy` | Same interface (for typing and custom test construction) | Concrete request wrapper and typed proxy class |
| `PluginMultiDict` | `get(key, default=None, type=None)`, `getlist(key)`, `keys()`, `values()`, `items()` | Multi-value dictionary preserving duplicate keys (`get()` returns the **last** value on duplicate keys) |
| `PluginUploadFile` | `async save(destination, *, max_bytes=None) -> int`, `async read(size=-1) -> bytes`, `async write(data)`, `async seek(offset)`, `async close()` | Uploaded file wrapper (`filename` may be `None`; `save()` does not create parent directories—call `mkdir(parents=True, exist_ok=True)` first) |
| `json_response` | `json_response(data=None, *, status_code=200, headers=None) -> JSONResponse` | Builds a standard JSON response (`data=None` returns `{}`) |
| `error_response` | `error_response(message: str, *, status_code=400, data=None, headers=None) -> JSONResponse` | Builds a standard error JSON response compatible with plugin view bridges |
| `file_response` | `file_response(path: str \| Path, *, filename=None, content_type=None, headers=None) -> FileResponse` | Builds a file download response |
| `stream_response` | `stream_response(content, *, content_type='text/event-stream', status_code=200, headers=None) -> StreamingResponse` | Builds a streaming response (defaults to SSE `text/event-stream`; read `request.*` before returning) |
| `bind_request_context` | `bind_request_context(request_: PluginRequest)` | Context manager binding a `PluginRequest` into `contextvars` (useful for unit tests) |

### 11.2 `astrbot.api.util` (All 6 Exports, consolidated in `4.30.0`)

Import: `from astrbot.api.util import session_waiter, SessionController, SessionFilter, get_astrbot_data_path, get_astrbot_plugin_data_path`

| Export | Key Signature & Methods | Introduced | Description |
| --- | --- | --- | --- |
| `@session_waiter` | `session_waiter(timeout: int=30, record_history_chains: bool=False)` | `3.4.36` | Decorates a 2-arg async function `(controller, event)` (**cannot decorate bound class methods with `self`**—define as an inner closure; extra args are ignored and `await waiter_fn(event)` always returns `None`, so pass values back via closure variables) |
| `SessionController` | `stop(error: Exception \| None=None)`, `keep(timeout: float=0, reset_timeout: bool=False)`, `get_history_chains() -> list[list[BaseMessageComponent]]`; attributes `timeout`, `ts`, `current_event`, `history_chains` | `3.4.36` | Session controller: `stop(error=...)` re-raises at the caller; **`keep(reset_timeout=True)` without `timeout > 0` stops the session immediately** |
| `SessionFilter` | `filter(self, event: AstrMessageEvent) -> str` | `3.4.36` | Base class for session grouping keys (`USER_SESSIONS` is shared globally across all plugins and platforms—include `event.get_platform_id()` and never return `""`) |
| `SessionWaiter` | Underlying multi-turn waiter manager class | `3.4.36` | Usually used via `@session_waiter` rather than instantiated directly |
| `get_astrbot_data_path` | `get_astrbot_data_path() -> str` | `<=3.4.0` | Returns AstrBot's global `data/` directory path as `str` (honors `ASTRBOT_ROOT`—never hardcode `./data`) |
| `get_astrbot_plugin_data_path` | `get_astrbot_plugin_data_path() -> str` | `4.10.3` | Returns `data/plugin_data/` as `str` (prefer `StarTools.get_data_dir()` for a single plugin) |

## 12. Platform Adapter Interfaces (`astrbot.api.platform`)

Import: `from astrbot.api.platform import Platform, PlatformMetadata, AstrBotMessage, AstrMessageEvent, MessageMember, Group, MessageSession, MessageType, register_platform_adapter` (also re-exports all `message_components`)

| Symbol | Key Signature / Fields & Methods | Introduced | Description |
| --- | --- | --- | --- |
| `@register_platform_adapter` | `register_platform_adapter(adapter_name: str, desc: str, default_config_tmpl: dict \| None=None, adapter_display_name: str \| None=None, logo_path: str \| None=None, support_streaming_message: bool=True, i18n_resources: dict[str, dict] \| None=None, config_metadata: dict \| None=None, support_ui_interaction: bool=False)` | `<=3.4.0` | Registers a custom platform adapter (`support_streaming_message` defaults to `True`—for non-streaming adapters, set `False` in **both** the decorator and `self.meta()` and override `send_streaming`; `logo_path` resolves relative to the adapter `.py` file; `config_metadata`/`i18n_resources` require a non-empty `default_config_tmpl` and keys should be prefixed with `<adapter_name>_`) |
| `Platform` | Required: `run()` (main loop), `meta() -> PlatformMetadata`; common overrides: `async send_by_session(session, message_chain)`, **sync `def create_event(message)`** (`>=4.26.0`, must NOT be `async def`), `async terminate()`, `get_client()`, `async webhook_callback(request)` (`DashboardRequest`), `unified_webhook() -> bool`; built-in helpers: `commit_event(event)`, `status`, `errors`, `last_error`, `record_error(msg, tb)`, `clear_errors()`, `get_stats()`, `client_self_id` | `<=3.4.0` | Abstract base class for platform adapters; subclasses must call `super().__init__(platform_config, event_queue)` |
| `PlatformMetadata` | Required: `name: str`, `description: str`, `id: str`; optional: `default_config_tmpl`, `adapter_display_name`, `logo_path`, `support_streaming_message`, `support_proactive_message`, `i18n_resources`, `config_metadata`, `support_ui_interaction` | `<=3.4.0` | Platform adapter metadata (`self.meta()` does not inherit `support_streaming_message` or other flags from `@register_platform_adapter`) |
| `AstrBotMessage` | `type: MessageType`, `self_id`, `session_id`, `message_id`, `sender: MessageMember`, `group: Group \| None`, `group_id` (read/write property), `message: list[BaseMessageComponent]`, `message_str: str`, `raw_message: object`, `timestamp: int` | `<=3.4.0` | Platform-agnostic inbound message model |
| `MessageMember` | `user_id: str`, `nickname: str \| None` | `<=3.4.0` | Sender or group member identity |
| `Group` | `group_id: str`, `group_name`, `group_avatar`, `group_owner`, `group_admins`, `members`, `member_count` | `3.5.0` | Group metadata (all fields except `group_id` may be `None`; enriched cross-platform metadata since `4.28.0`) |
| `MessageSession` | `platform_name`, `message_type: MessageType`, `session_id` (`platform_id` is `init=False` read-only—pass `platform_name=<platform_id>` when constructing); staticmethod `from_str(session_str)`; `str(session)` formats the UMO | `<=3.4.0` | Structured session identifier converting cleanly to/from UMO strings |
| `MessageType` | `GROUP_MESSAGE='GroupMessage'` / `FRIEND_MESSAGE='FriendMessage'` / `OTHER_MESSAGE='OtherMessage'` | `<=3.4.0` | Message conversation type enum |

## 13. Other Plugin Conventions & Extension Capabilities

| Capability | Introduced | Description |
| --- | --- | --- |
| Bundled plugin `skills/` directory | `4.24.2` | Place `skills/<name>/SKILL.md` or `skills/SKILL.md` in your plugin directory for automatic discovery by Skill Manager |
| Plugin i18n `.astrbot-plugin/i18n/` | `4.24.2` | Provide locale-keyed JSON translations for `metadata`, `config`, and `views` |
| Standalone plugin page `plugin_page` | `4.24.2` | Render standalone WebUI pages via `views/<name>/index.html` (legacy `pages/` supported) + `window.AstrBotPluginView` |
| ChatUI interactive cards & workbenches | `4.30.0` | `chat_message` / `chat_workbench` / `chat_workbench_with_launcher` views + `event.view_result()` + `@filter.ui_action` |
| Cross-platform interactive buttons `ActionRow` / `Button` | `4.29.4` | Attach buttons to message chains and handle clicks via `@filter.button_action` |
| `ProviderRequest.extra_user_content_parts` | `4.10.3` | Append ephemeral context blocks to user messages (`TextPart.mark_as_temp()` since `4.24.2`) |
| Root `CHANGELOG.md` | `4.11.2` | Displayed directly inside the plugin detail view and update dialog |
| Root `requirements.txt` / `logo.png` | `<=3.4.0` | Auto-installs Python dependencies on install/load and provides the plugin icon in WebUI/marketplace |
| Python `>= 3.12` runtime requirement | `4.30.0` | AstrBot `>=4.30.0` enforces a Python `3.12+` runtime environment |
| Unified MCP tool naming `mcp__<server>__<tool>` | `4.30.0` | MCP tools are registered as `mcp__<server>__<tool>`, affecting lookups, toggles, and tool hooks |

### 13.1 Frontend View Bridge API (`window.AstrBotPluginView`, alias `window.AstrBotPluginPage`)

> Available inside `views/<name>/index.html` (`plugin_page` & Web API bridge since `4.24.2`; `view.*` and `chat.*` since `4.30.0`). The host also injects `data-theme="dark|light"` and CSS theme variables `--astrbot-color-{primary,secondary,on-primary,text,text-secondary,background,surface,border,error}`.

| Method Signature | Supported View Targets | Description |
| --- | --- | --- |
| `await ready() -> Context` | All | Waits for host context initialization (auto-enables `ResizeObserver` height sync clamped to `80px–1000px` for `chat_message`; on resident workbenches `ready()` may resolve early with `sessionId: undefined`—subscribe to `onContext()` for live session updates) |
| `getContext() -> Context \| null` / `onContext(handler) -> unsubscribe` | All | Reads (`null` before `ready()` resolves) or subscribes to host context updates (theme, locale, `sessionId`, `target`, `pageName`, `view`, etc.) |
| `getLocale()` / `getI18n()` / `t(key, fallback)` | All | Reads current locale and view i18n dictionary, translating keys with optional fallback |
| `view.subscribe(handler) -> unsubscribe` | `chat_message` / message-created `chat_workbench*` | Subscribes to persisted interactive view snapshots (`id`, `revision`, `data`; registered view name is on `context.pageName`) |
| `await view.action(actionId, data=null)` | `chat_message` / message-created `chat_workbench*` | Invokes backend `@filter.ui_action(actionId)` and applies the returned snapshot update |
| `await chat.fill(text)` / `await chat.send(text)` | Resident `chat_workbench_with_launcher` | Populates the ChatUI composer or sends a message directly on behalf of the user (not supported in message-created views with `context.view`) |
| `await apiGet(endpoint, params)` / `await apiPost(endpoint, body)` | `plugin_page` / resident `chat_workbench_with_launcher` | Calls GET / POST endpoints registered by this plugin via `context.register_web_api()` (rejects with `UNSUPPORTED_CAPABILITY` inside message cards) |
| `await upload(endpoint, file)` / `await download(endpoint, params, filename)` | `plugin_page` / resident `chat_workbench_with_launcher` | Uploads a browser `File` or downloads a file from the plugin's Web API |
| `await subscribeSSE(endpoint, handlers, params)` / `await unsubscribeSSE(subId)` | `plugin_page` / resident `chat_workbench_with_launcher` | Subscribes to or cancels a plugin `stream_response()` SSE stream (`handlers`: `onOpen` / `onMessage` / `onClose` / `onError`) |
