# 其他核心接口与杂项

本页整理插件开发中常用的其余 `Context` 核心管理器、`StarTools` 工具类以及底层平台访问接口。

## 读取 AstrBot 全局与会话配置（`>= v4.0.0`）

`self.context.get_config(umo=...)` 用于读取 AstrBot 生效的配置文件；传入 `umo` 时会自动解析该会话绑定的配置文件及会话字段覆盖（`>= v4.30.0`），省略 `umo` 时返回默认配置文件：

```python
# 当前会话生效的配置
cfg = self.context.get_config(umo=event.unified_msg_origin)
wake_prefixes = cfg.get("wake_prefix", [])

# 默认全局配置
default_cfg = self.context.get_config()

# 通过 astrbot_config_mgr 单行读取顶层配置键（注意：首个位置参数是 umo 而非 key！）
acm = self.context.astrbot_config_mgr
wake_prefixes = acm.g(event.unified_msg_origin, "wake_prefix", [])
conf_info = acm.get_conf_info(event.unified_msg_origin)  # {"id": ..., "name": ..., "path": ...}
```

> [!WARNING]
> - 在消息事件处理器中调用 `context.get_config(umo)` 或 `astrbot_config_mgr.get_conf(umo)`（注意 `get_conf` 无默认参数）返回的是只读 `AstrBotConfigSnapshot`，调用 `.save_config()` / `.save_config_async()` 会抛出 `ValueError`。
> - `astrbot_config_mgr.g(umo=None, key=None, default=None)` 的第一个参数是 `umo` 且仅支持顶层键（不支持点号嵌套路径）；写成 `acm.g("wake_prefix")` 会静默返回 `None`。

## 知识库管理器 `context.kb_manager`（`>= v4.5.0`）

插件可通过 `self.context.kb_manager` 创建知识库、上传文档与执行融合检索：

```python
# 1. 创建知识库（embedding_provider_id 必填，传 None 会抛 ValueError）
eps = self.context.get_all_embedding_providers()
helper = await self.context.kb_manager.create_kb(
    kb_name="docs",
    embedding_provider_id=eps[0].meta().id,
)

# 2. 上传文档（file_type 必须是不带点的小写扩展名，且 file_name 须带匹配后缀）
# 支持的 file_type: "md" | "txt" | "markdown" | "rst" | "adoc" | "xlsx" | "docx" | "xls" | "epub" | "pdf"
doc = await helper.upload_document(
    file_name="faq.md",
    file_content=b"# FAQ\nHello AstrBot",
    file_type="md",
)
# 或直接写入已分块文本（此时 file_content 可传 None）：
# doc = await helper.upload_document(file_name="notes.txt", file_content=None, file_type="txt", pre_chunked_text=["块 1", "块 2"])

# 3. 融合检索（kb_names 优先按名称匹配，其次按 kb_id 匹配）
res = await self.context.kb_manager.retrieve(
    query="如何开发 AstrBot 插件",
    kb_names=["docs"],
    top_k_fusion=20,
    top_m_final=5,
)
# 注意：无匹配知识库时返回 {}，0 命中时返回 None，所有匹配知识库初始化失败时抛 ValueError
if res and res.get("results"):
    prompt_ctx: str = res["context_text"]
    for item in res["results"]:
        # item 键：chunk_id, doc_id, kb_id, kb_name, doc_name, chunk_index, content, score, char_count
        self.logger.info("%s (%.3f): %s", item["doc_name"], item["score"], item["content"])
```

> [!WARNING]
> - `update_kb(kb_id, kb_name, ...)` 若省略 `rerank_provider_id`，会用默认值 `None` **清除原有的重排模型**；更新其他字段时请显式传回 `rerank_provider_id=helper.kb.rerank_provider_id`。
> - `upload_document()` / `upload_from_url()` 的 `progress_callback` 必须是异步函数 `async def cb(stage, current, total)`；`upload_from_url()` 要求全局配置已设置 `provider_settings.websearch_tavily_key`，否则抛 `ValueError`。
> - 调用 `helper.get_chunks_by_doc_id()`（返回键 `chunk_id` / `doc_id` / `kb_id` / `chunk_index` / `content` / `char_count`）、`delete_document()` 或 `delete_chunk(chunk_id, doc_id)` 前请先检查 `helper.init_error is None`。
> - 常用模型属性：`KnowledgeBase` 含 `kb_id` / `kb_name` / `description` / `emoji` / `embedding_provider_id` / `rerank_provider_id` / `chunk_size` / `chunk_overlap` / `top_k_dense` / `top_k_sparse` / `top_m_final` / `doc_count` / `chunk_count`；`KBDocument` 含 `doc_id` / `kb_id` / `doc_name` / `file_type` / `file_size` / `chunk_count`。

## 定时任务管理器 `context.cron_manager`（`>= v4.14.0`）

支持两类任务：`add_basic_job()`（定时执行 Python 回调）与 `add_active_job()`（持久化主动唤醒 Agent）：

```python
from datetime import datetime, timedelta, timezone
from astrbot.api.event import MessageChain

# 1. 基础回调任务（同步/异步回调均支持，payload 须可 JSON 序列化并按 handler(**payload) 解包）
async def notify(target_umo: str, text: str) -> None:
    await self.context.send_message(target_umo, MessageChain().message(text))


basic_job = await self.context.cron_manager.add_basic_job(
    name="my_plugin_daily",
    cron_expression="0 9 * * *",  # 5 位标准 crontab（0 与 7 均表示周日）
    handler=notify,
    payload={"target_umo": event.unified_msg_origin, "text": "早上好！"},
    timezone="Asia/Shanghai",
)

# 2. 主动唤醒 Agent 任务（支持 5 位 cron，或 run_once=True + run_at 一次性定时提醒）
active_job = await self.context.cron_manager.add_active_job(
    name="remind_once",
    cron_expression=None,
    run_once=True,
    run_at=datetime.now(timezone.utc) + timedelta(minutes=10),  # 须传 datetime 实例，非 str
    payload={
        "session": event.unified_msg_origin,  # 必填！键名是 "session" 而非 "umo"
        "note": "提醒用户开会",                # 可选，注入唤醒提示词
        "origin": "tool",                     # 默认 "tool"（member 权限）；"api" 触发 admin 权限
        "sender_id": event.get_sender_id(),
    },
    timezone="Asia/Shanghai",
)

# 查询实时下次运行时间（刚创建后请用此方法而非 job.next_run_time）
next_at = self.context.cron_manager.get_next_run_time(basic_job.job_id)
jobs = await self.context.cron_manager.list_jobs(job_type="basic")  # "basic" | "active_agent" | None
await self.context.cron_manager.delete_job(basic_job.job_id)        # 传入 job.job_id（UUID），非 DB 整型 id
```

> [!WARNING]
> - `add_basic_job()` 的内存回调在重启后不会自动恢复，且会写入数据库记录——插件务必在 `terminate()` 中删除自己创建的基础任务。
> - `add_active_job()` 的 `run_once=True` 任务触发后会自动删除（但手动调用 `run_job_now()` 会忽略 `enabled` 且不会删除 `run_once` 任务）。
> - `update_job(job_id, **kwargs)` 支持 `name`、`cron_expression`、`timezone`、`payload`、`description`、`enabled`、`persistent`、`run_once`、`status`、`next_run_time`、`last_run_at`、`last_error`——**不接受 `run_at`**，修改一次性触发时间请更新 `payload={**job.payload, "run_at": new_dt.isoformat()}`。

## 群聊消息历史 `context.message_history_manager`（`>= v4.0.0`，群聊持久化与 `insert_message_chain()` 自 `v4.27.0`，`count()` 自 `v4.29.0`）

当开启群聊历史记录（`provider_ltm_settings.group_message_history_enable`）时，群聊的 `user_id` 约定为 **`event.unified_msg_origin`**（而 WebChat 下 `platform_id="webchat"` 时 `user_id` 为 `session_id` 而非 UMO）：

```python
records = await self.context.message_history_manager.get(
    platform_id=event.get_platform_id(),
    user_id=event.unified_msg_origin,
    page=1,
    page_size=20,
)
# get() 返回最新一页并按时间升序（旧 → 新）排列；PlatformMessageHistory 含 id/platform_id/user_id/sender_id/sender_name/content/turn_id/is_active/created_at
for rec in records:
    role = rec.content.get("type")  # "user" 或 "bot"（不是 "assistant"）
    texts = [p.get("text", "") for p in rec.content.get("message", []) if p.get("type") == "plain"]
    self.logger.info("[%s] %s: %s", role, rec.sender_name, "".join(texts))

# 写入消息链（role 须传 "user" 或 "bot"）
await self.context.message_history_manager.insert_message_chain(
    platform_id=event.get_platform_id(),
    user_id=event.unified_msg_origin,
    message_chain=MessageChain().message("记录一条消息"),
    role="bot",
)
```

> [!WARNING]
> **注意 `delete(platform_id, user_id, offset_sec=86400)` 的时间窗口方向**：底层 SQL 删除的是**最近 `offset_sec` 秒内**（`created_at >= now - offset_sec`）的记录，而**不是**早于 `offset_sec` 秒的旧记录！若要清空该会话全部记录，请传入极大值（如 `offset_sec=99999999`）。

## `StarTools` 静态工具类（`>= v3.5.3`）

`StarTools`（`from astrbot.api.star import StarTools`）封装了常用的静态辅助方法：

- `StarTools.get_data_dir(plugin_name=None) -> Path`（`>= v3.5.3`）：自动创建并返回 `data/plugin_data/<plugin_name>` 绝对路径（子模块调用须显式传 `plugin_name`）。
- `await StarTools.send_message(session, message_chain) -> bool`：按 UMO 主动发送消息。
- `await StarTools.create_message(...)` / `await StarTools.create_event(abm, platform="aiocqhttp", is_wake=True)`（`>= v3.5.3`，委托 `Platform.create_event()` 钩子自 `v4.26.0`）：构造并向目标平台提交合成消息事件。
- `await StarTools.activate_llm_tool_async(name)` / `deactivate_llm_tool_async(name)`（`>= v4.27.3`）：异步启停函数工具。

合成事件完整示例（注意 `type` 仅接受 `"GroupMessage"` / `"FriendMessage"` / `"OtherMessage"`；**默认 `is_wake=True` 会跳过 `WakingCheckStage`，导致 `@filter.command` 和默认 LLM 不会触发，如需触发指令/LLM 请传 `is_wake=False`**）：

```python
from astrbot.api.message_components import Plain
from astrbot.api.platform import MessageMember
from astrbot.api.star import StarTools

abm = await StarTools.create_message(
    type="FriendMessage",          # 仅 "GroupMessage" | "FriendMessage" | "OtherMessage"
    self_id="bot_id",
    session_id="user_123",
    sender=MessageMember(user_id="user_123", nickname="Alice"),
    message=[Plain("/help")],
    message_str="/help",
    group_id="",                   # GroupMessage 时须填非空群号
)
# platform 优先匹配平台实例 ID，其次匹配适配器类型名
await StarTools.create_event(abm, platform=event.get_platform_id(), is_wake=False)
```

## 查询与重载插件、平台状态与 Provider 监听

```python
from astrbot.api.provider import ProviderType

# 1. 查询或热重载插件（reload_star >= v4.30.4，传入 metadata.yaml 中的 name，非 author/name）
plugins = self.context.get_all_stars()
target = self.context.get_registered_star("astrbot_plugin_example")
ok, err = await self.context.reload_star("astrbot_plugin_example")
# 注意：严禁在 Star.initialize() 或 Star.terminate() 内 await reload_star()（会因 _pm_lock 死锁）
# 首次加载未载入插件时，目录 data/plugins/<name> 须为非符号链接、同名且为合法 Python 标识符

# 2. 获取运行中的平台适配器与统计（含内置 WebChatAdapter）
platforms = self.context.platform_manager.get_insts()
stats = self.context.platform_manager.get_all_stats()
# stats = {
#   "platforms": [{"id", "type", "display_name", "status", "started_at", "error_count", "last_error", "unified_webhook", "meta"}],
#   "summary": {"total", "running", "error", "total_errors"},
# }

# 3. 获取群详情（私聊返回 None；部分平台不填充 members，优先结合 member_count）
group = await event.get_group()
if group is not None:
    count = group.member_count or len(group.members or [])

# 4. 监听 Provider 切换与会话级切换（hook 必须是同步函数！异步回调不会被 await）
def on_provider_changed(provider_id: str, provider_type: ProviderType, umo: str | None) -> None:
    self.logger.info("Provider switched: %s -> %s (umo=%s)", provider_type, provider_id, umo)


self.context.provider_manager.register_provider_change_hook(on_provider_changed)

# 会话级切换仅支持 CHAT_COMPLETION / SPEECH_TO_TEXT / TEXT_TO_SPEECH；全局切换仅对 DECISION 生效
await self.context.provider_manager.set_provider(
    provider_id="openai_gpt4o",
    provider_type=ProviderType.CHAT_COMPLETION,
    umo=event.unified_msg_origin,
)
```

> [!NOTE]
> `context.provider_manager.get_using_provider_async(provider_type, umo=None)` 仅支持 `CHAT_COMPLETION` / `SPEECH_TO_TEXT` / `TEXT_TO_SPEECH` / `DECISION`（传入 `EMBEDDING` 或 `RERANK` 会抛出 `ValueError`，获取这两类请使用 `context.get_all_embedding_providers()` / `context.get_all_rerank_providers()` 或 `context.get_provider_by_id()`）。另注意 `provider_manager.get_provider_by_id()` 是异步方法，而 `context.get_provider_by_id()` 是同步方法。

## 底层平台适配器访问与协议端 API

> [!WARNING]
> 直接依赖特定平台适配器内部类属于底层用法，接口可能随协议端升级变动，且无法跨平台通用。

### 按平台 ID 获取平台适配器实例（`>= v4.0.0`）

```python
from astrbot.api.event import AstrMessageEvent, filter


@filter.command("test")
async def test_(self, event: AstrMessageEvent):
    platform_id = event.get_platform_id()
    platform = self.context.get_platform_inst(platform_id)
    if platform is None:
        return
    # 旧版 context.get_platform(...) 自 v4.0.0 起已废弃，请勿使用
```

### 调用 OneBot v11 协议端 API（`aiocqhttp`）

```python
from astrbot.api.event import AstrMessageEvent, filter


@filter.command("recall_demo")
async def recall_demo(self, event: AstrMessageEvent):
    if event.get_platform_name() == "aiocqhttp":
        from astrbot.core.platform.sources.aiocqhttp.aiocqhttp_message_event import (
            AiocqhttpMessageEvent,
        )

        assert isinstance(event, AiocqhttpMessageEvent)
        ret = await event.bot.api.call_action(
            "delete_msg",
            message_id=event.message_obj.message_id,
        )
        self.logger.info("delete_msg result: %s", ret)
```
