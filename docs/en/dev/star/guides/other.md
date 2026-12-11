# Other Core APIs & Utilities

This page covers additional `Context` managers, `StarTools` helpers, and low-level platform adapter access available to plugins.

## Reading Global and Session Configs (`>= v4.0.0`)

Use `self.context.get_config(umo=...)` to read AstrBot's effective configuration. Passing `umo` resolves the profile bound to that session plus any per-session overrides (`>= v4.30.0`); omitting `umo` returns the default profile:

```python
# Effective configuration for the current session
cfg = self.context.get_config(umo=event.unified_msg_origin)
wake_prefixes = cfg.get("wake_prefix", [])

# Default global configuration
default_cfg = self.context.get_config()

# Read a top-level key via astrbot_config_mgr (note: `umo` is the FIRST positional arg, not `key`!)
acm = self.context.astrbot_config_mgr
wake_prefixes = acm.g(event.unified_msg_origin, "wake_prefix", [])
conf_info = acm.get_conf_info(event.unified_msg_origin)  # {"id": ..., "name": ..., "path": ...}
```

> [!WARNING]
> - Inside message handlers, `context.get_config(umo)` and `astrbot_config_mgr.get_conf(umo)` (which has no default argument) return a read-only `AstrBotConfigSnapshot`; calling `.save_config()` or `.save_config_async()` raises `ValueError`.
> - `astrbot_config_mgr.g(umo=None, key=None, default=None)` takes `umo` first and supports top-level keys only (no dotted nested paths); calling `acm.g("wake_prefix")` silently returns `None`.

## Knowledge Base Manager `context.kb_manager` (`>= v4.5.0`)

Create knowledge bases, ingest documents, and run hybrid retrieval through `self.context.kb_manager`:

```python
# 1. Create a knowledge base (`embedding_provider_id` is required—passing None raises ValueError)
eps = self.context.get_all_embedding_providers()
helper = await self.context.kb_manager.create_kb(
    kb_name="docs",
    embedding_provider_id=eps[0].meta().id,
)

# 2. Upload a document (`file_type` must be a lowercase extension WITHOUT a leading dot, and `file_name` must have a matching suffix)
# Accepted file_type values: "md" | "txt" | "markdown" | "rst" | "adoc" | "xlsx" | "docx" | "xls" | "epub" | "pdf"
doc = await helper.upload_document(
    file_name="faq.md",
    file_content=b"# FAQ\nHello AstrBot",
    file_type="md",
)
# Or ingest pre-chunked strings (`file_content=None` is allowed):
# doc = await helper.upload_document(file_name="notes.txt", file_content=None, file_type="txt", pre_chunked_text=["Chunk 1", "Chunk 2"])

# 3. Hybrid retrieval (`kb_names` matches `kb_name` first, falling back to UUID `kb_id`)
res = await self.context.kb_manager.retrieve(
    query="How to develop an AstrBot plugin",
    kb_names=["docs"],
    top_k_fusion=20,
    top_m_final=5,
)
# Note: returns {} when no KB matches, None on 0 hits, and raises ValueError if all matched KBs have init_error
if res and res.get("results"):
    prompt_ctx: str = res["context_text"]
    for item in res["results"]:
        # item keys: chunk_id, doc_id, kb_id, kb_name, doc_name, chunk_index, content, score, char_count
        self.logger.info("%s (%.3f): %s", item["doc_name"], item["score"], item["content"])
```

> [!WARNING]
> - `update_kb(kb_id, kb_name, ...)` unconditionally overwrites `rerank_provider_id`—omitting it passes `None` and **clears the existing reranker**! Always pass `rerank_provider_id=helper.kb.rerank_provider_id` when preserving it.
> - `progress_callback` on `upload_document()` / `upload_from_url()` must be an async function `async def cb(stage, current, total)`. `upload_from_url()` requires `provider_settings.websearch_tavily_key` in global config (otherwise raises `ValueError`).
> - Check `helper.init_error is None` before calling `get_chunks_by_doc_id()` (returns keys `chunk_id`, `doc_id`, `kb_id`, `chunk_index`, `content`, `char_count`), `delete_document()`, or `delete_chunk(chunk_id, doc_id)`.
> - Key model fields: `KnowledgeBase` (`kb_id`, `kb_name`, `description`, `emoji`, `embedding_provider_id`, `rerank_provider_id`, `chunk_size`, `chunk_overlap`, `top_k_dense`, `top_k_sparse`, `top_m_final`, `doc_count`, `chunk_count`); `KBDocument` (`doc_id`, `kb_id`, `doc_name`, `file_type`, `file_size`, `chunk_count`).

## Cron Job Manager `context.cron_manager` (`>= v4.14.0`)

Schedule either Python callbacks (`add_basic_job`) or persistent proactive Agent wakeups (`add_active_job`):

```python
from datetime import datetime, timedelta, timezone
from astrbot.api.event import MessageChain

# 1. Basic callback job (supports sync & async handlers; JSON-serializable payload unpacked via handler(**payload))
async def notify(target_umo: str, text: str) -> None:
    await self.context.send_message(target_umo, MessageChain().message(text))


basic_job = await self.context.cron_manager.add_basic_job(
    name="my_plugin_daily",
    cron_expression="0 9 * * *",  # 5-field crontab (0 and 7 both mean Sunday)
    handler=notify,
    payload={"target_umo": event.unified_msg_origin, "text": "Good morning!"},
    timezone="Asia/Shanghai",
)

# 2. Active Agent job (5-field cron or one-shot `run_once=True` + `run_at`)
active_job = await self.context.cron_manager.add_active_job(
    name="remind_once",
    cron_expression=None,
    run_once=True,
    run_at=datetime.now(timezone.utc) + timedelta(minutes=10),  # must be datetime, NOT str
    payload={
        "session": event.unified_msg_origin,  # REQUIRED key is "session", NOT "umo"
        "note": "Remind the user about the meeting",  # optional task instruction
        "origin": "tool",                     # default "tool" (member role); "api" grants admin role
        "sender_id": event.get_sender_id(),
    },
    timezone="Asia/Shanghai",
)

# Read live next run time (use this right after creation instead of job.next_run_time)
next_at = self.context.cron_manager.get_next_run_time(basic_job.job_id)
jobs = await self.context.cron_manager.list_jobs(job_type="basic")  # "basic" | "active_agent" | None
await self.context.cron_manager.delete_job(basic_job.job_id)        # pass job.job_id (UUID), not DB integer id
```

> [!WARNING]
> - In-memory `add_basic_job()` handlers do not survive restarts even though a DB row is inserted—delete them in `terminate()`.
> - `run_once=True` active jobs auto-delete after firing (whereas `run_job_now()` ignores `enabled` and does not delete `run_once` jobs).
> - `update_job(job_id, **kwargs)` accepts `name`, `cron_expression`, `timezone`, `payload`, `description`, `enabled`, `persistent`, `run_once`, `status`, `next_run_time`, `last_run_at`, and `last_error`—it does **not** accept `run_at` (update `payload={**job.payload, "run_at": new_dt.isoformat()}` instead).

## Group Message History `context.message_history_manager` (`>= v4.0.0`; group persistence & `insert_message_chain()` since `v4.27.0`, `count()` since `v4.29.0`)

When group message history persistence (`provider_ltm_settings.group_message_history_enable`) is enabled, group history keys `user_id` by **`event.unified_msg_origin`** (whereas `platform_id="webchat"` uses WebChat `session_id`, not full UMO):

```python
records = await self.context.message_history_manager.get(
    platform_id=event.get_platform_id(),
    user_id=event.unified_msg_origin,
    page=1,
    page_size=20,
)
# get() returns the newest page sorted oldest-to-newest; PlatformMessageHistory fields: id, platform_id, user_id, sender_id, sender_name, content, turn_id, is_active, created_at
for rec in records:
    role = rec.content.get("type")  # "user" or "bot" (NOT "assistant")
    texts = [p.get("text", "") for p in rec.content.get("message", []) if p.get("type") == "plain"]
    self.logger.info("[%s] %s: %s", role, rec.sender_name, "".join(texts))

# Persist a MessageChain (`role` must be "user" or "bot")
await self.context.message_history_manager.insert_message_chain(
    platform_id=event.get_platform_id(),
    user_id=event.unified_msg_origin,
    message_chain=MessageChain().message("Logged message"),
    role="bot",
)
```

> [!WARNING]
> **Reversed window direction on `delete(platform_id, user_id, offset_sec=86400)`**: the SQL query deletes rows **within the last `offset_sec` seconds** (`created_at >= now - offset_sec`), **not** rows older than `offset_sec`! Pass a large value such as `offset_sec=99999999` to clear all entries.

## `StarTools` Utility Class (`>= v3.5.3`)

`StarTools` (`from astrbot.api.star import StarTools`) exposes convenience static methods:

- `StarTools.get_data_dir(plugin_name=None) -> Path` (`>= v3.5.3`): creates and returns `data/plugin_data/<plugin_name>` (pass `plugin_name` explicitly when calling from helper submodules).
- `await StarTools.send_message(session, message_chain) -> bool`: proactively sends a `MessageChain` to a UMO.
- `await StarTools.create_message(...)` / `await StarTools.create_event(abm, platform="aiocqhttp", is_wake=True)` (`>= v3.5.3`; delegates to `Platform.create_event()` since `v4.26.0`): builds and commits a synthetic event through a platform adapter.
- `await StarTools.activate_llm_tool_async(name)` / `deactivate_llm_tool_async(name)` (`>= v4.27.3`): asynchronously toggles registered function tools.

Complete synthetic event example (`type` accepts only `"GroupMessage"`, `"FriendMessage"`, or `"OtherMessage"`; **default `is_wake=True` skips `WakingCheckStage`, preventing `@filter.command` and the default LLM from running—pass `is_wake=False` to trigger commands or default LLM**):

```python
from astrbot.api.message_components import Plain
from astrbot.api.platform import MessageMember
from astrbot.api.star import StarTools

abm = await StarTools.create_message(
    type="FriendMessage",          # ONLY "GroupMessage" | "FriendMessage" | "OtherMessage"
    self_id="bot_id",
    session_id="user_123",
    sender=MessageMember(user_id="user_123", nickname="Alice"),
    message=[Plain("/help")],
    message_str="/help",
    group_id="",                   # set non-empty group_id when type="GroupMessage"
)
# `platform` matches instance ID first, then adapter type name
await StarTools.create_event(abm, platform=event.get_platform_id(), is_wake=False)
```

## Querying & Reloading Plugins, Platform Stats & Provider Hooks

```python
from astrbot.api.provider import ProviderType

# 1. Inspect or hot-reload plugins (`reload_star` >= v4.30.4; pass metadata `name`, NOT `author/name`)
plugins = self.context.get_all_stars()
target = self.context.get_registered_star("astrbot_plugin_example")
ok, err = await self.context.reload_star("astrbot_plugin_example")
# Never await reload_star() inside Star.initialize() or Star.terminate() (`_pm_lock` deadlock!).
# First-time loading requires a non-symlink `data/plugins/<name>` directory whose name is a valid Python identifier.

# 2. List active platform adapters and stats (includes built-in WebChatAdapter)
platforms = self.context.platform_manager.get_insts()
stats = self.context.platform_manager.get_all_stats()
# stats = {
#   "platforms": [{"id", "type", "display_name", "status", "started_at", "error_count", "last_error", "unified_webhook", "meta"}],
#   "summary": {"total", "running", "error", "total_errors"},
# }

# 3. Fetch group metadata (returns None in private chats; some adapters omit `members`)
group = await event.get_group()
if group is not None:
    count = group.member_count or len(group.members or [])

# 4. Listen for provider switches & switch per-session providers (`hook` MUST be synchronous!)
def on_provider_changed(provider_id: str, provider_type: ProviderType, umo: str | None) -> None:
    self.logger.info("Provider switched: %s -> %s (umo=%s)", provider_type, provider_id, umo)


self.context.provider_manager.register_provider_change_hook(on_provider_changed)

# Per-session set_provider supports CHAT_COMPLETION / SPEECH_TO_TEXT / TEXT_TO_SPEECH; global (umo=None) applies to DECISION
await self.context.provider_manager.set_provider(
    provider_id="openai_gpt4o",
    provider_type=ProviderType.CHAT_COMPLETION,
    umo=event.unified_msg_origin,
)
```

> [!NOTE]
> `context.provider_manager.get_using_provider_async(provider_type, umo=None)` only supports `CHAT_COMPLETION`, `SPEECH_TO_TEXT`, `TEXT_TO_SPEECH`, and `DECISION` (`EMBEDDING` and `RERANK` raise `ValueError`—use `context.get_all_embedding_providers()` / `context.get_all_rerank_providers()` or `context.get_provider_by_id()` instead). Also note that `provider_manager.get_provider_by_id()` is `async`, whereas `context.get_provider_by_id()` is synchronous.

## Low-Level Platform Adapter Access

> [!WARNING]
> Reaching into platform-specific adapter internals is not portable across platforms and may change as protocol implementations evolve.

### Get a Platform Adapter Instance by ID (`>= v4.0.0`)

```python
from astrbot.api.event import AstrMessageEvent, filter


@filter.command("test")
async def test_(self, event: AstrMessageEvent):
    platform_id = event.get_platform_id()
    platform = self.context.get_platform_inst(platform_id)
    if platform is None:
        return
    # Legacy context.get_platform(...) is deprecated since v4.0.0.
```

### Calling OneBot v11 Protocol APIs (`aiocqhttp`)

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
