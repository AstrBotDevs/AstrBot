import asyncio
import traceback
from asyncio import Queue
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from functools import partial

from astrbot.core import logger
from astrbot.core.config.astrbot_config import AstrBotConfig
from astrbot.core.log import log_context
from astrbot.core.star.star_handler import EventType, star_handlers_registry, star_map
from astrbot.core.utils.plugin_scope import plugin_scope
from astrbot.core.utils.webhook_utils import (
    WebhookConfig,
    ensure_platform_webhook_config,
)

from .platform import Platform, PlatformStatus, StatefulPlatform
from .register import platform_cls_map
from .sources.webchat.webchat_adapter import WebChatAdapter


@dataclass
class PlatformTasks:
    run: asyncio.Task
    wrapper: asyncio.Task


class PlatformManager:
    def __init__(self, config: AstrBotConfig, event_queue: Queue) -> None:
        self.platform_insts: list[Platform] = []
        """Loaded Platform instances."""

        self._inst_map: dict[str, Platform] = {}
        self._bot_locks: dict[str, asyncio.Lock] = {}
        self._bot_lock_owners: dict[str, tuple[asyncio.Task, int]] = {}
        self._platform_tasks: dict[str, PlatformTasks] = {}
        self._terminating: set[asyncio.Task[None]] = set()
        self._shutting_down = False
        self._shutdown_lock = asyncio.Lock()

        self.astrbot_config = config
        self.platforms_config = config["platform"]
        self.settings = config["platform_settings"]
        """The default configuration is used here for maximum compatibility.

        The unique_session setting requires special handling. All references to
        unique_session in the project must use the default configuration.
        """
        self.event_queue = event_queue

    def _is_valid_platform_id(self, platform_id: str | None) -> bool:
        if not platform_id:
            return False
        return ":" not in platform_id and "!" not in platform_id

    def _sanitize_platform_id(self, platform_id: str | None) -> tuple[str | None, bool]:
        if not platform_id:
            return platform_id, False
        sanitized = platform_id.replace(":", "_").replace("!", "_")
        return sanitized, sanitized != platform_id

    def _start_platform_task(self, task_name: str, inst: Platform) -> None:
        run_task = asyncio.create_task(
            self._run_platform(inst),
            name=task_name,
        )
        wrapper_task = asyncio.create_task(
            self._task_wrapper(run_task, platform=inst),
            name=f"{task_name}_wrapper",
        )
        self._platform_tasks[inst.client_self_id] = PlatformTasks(
            run=run_task,
            wrapper=wrapper_task,
        )

    async def _run_platform(self, inst: Platform) -> None:
        """Run an adapter with its platform metadata bound to emitted logs.

        Args:
            inst: Platform adapter instance to run.
        """
        meta = inst.meta()
        platform_id = meta.id or inst.config.get("id")
        with log_context(platform_id, meta.name):
            await inst.run()

    async def _stop_platform_task(self, client_id: str) -> None:
        tasks = self._platform_tasks.pop(client_id, None)
        if not tasks:
            return
        for task in (tasks.run, tasks.wrapper):
            if not task.done():
                task.cancel()
        await asyncio.gather(tasks.run, tasks.wrapper, return_exceptions=True)

    async def _terminate_inst_and_tasks(self, inst: Platform) -> None:
        # Leave the adapter available for retry until cleanup actually starts.
        self.platform_insts.remove(inst)
        client_id = inst.client_self_id
        try:
            if getattr(inst, "terminate", None):
                try:
                    await inst.terminate()
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    logger.error(
                        "Failed to terminate platform adapter: client_id=%s, error=%s",
                        client_id,
                        e,
                    )
                    logger.error(traceback.format_exc())
        finally:
            await self._stop_platform_task(client_id)

    async def initialize(self) -> None:
        """初始化所有平台适配器"""
        for platform in self.platforms_config:
            try:
                if ensure_platform_webhook_config(platform):
                    self.astrbot_config.save_config()
                await self.load_platform(platform)
            except Exception as e:
                logger.error(f"Failed to initialize platform adapter {platform}: {e}")

        # 网页聊天
        if self._shutting_down:
            return
        webchat_inst = WebChatAdapter({}, self.settings, self.event_queue)
        self.platform_insts.append(webchat_inst)
        self._start_platform_task("webchat", webchat_inst)

    async def _persist_platform_state(
        self, config: dict, client_id: str, state: Mapping[str, object]
    ) -> bool:
        current = self._inst_map.get(config["id"])
        if current is None or current.client_self_id != client_id:
            return False
        # A dashboard edit can replace the row before the old adapter stops.
        if not any(row is config for row in self.astrbot_config["platform"]):
            return False
        config.update(state)
        return await self.astrbot_config.save_config_async()

    async def load_platform(
        self, platform_config: dict, *, dispatch_loaded_handlers: bool = True
    ) -> None:
        """实例化一个平台"""
        # A reload may have been awaiting the old adapter when shutdown began.
        if self._shutting_down:
            return

        # 动态导入
        try:
            if not platform_config["enable"]:
                return
            platform_id = platform_config.get("id")
            if not self._is_valid_platform_id(platform_id):
                sanitized_id, changed = self._sanitize_platform_id(platform_id)
                if sanitized_id and changed:
                    logger.warning(
                        "Platform ID %r contains invalid ':' or '!' characters and "
                        "was changed to %r.",
                        platform_id,
                        sanitized_id,
                    )
                    platform_config["id"] = sanitized_id
                    self.astrbot_config.save_config()
                else:
                    logger.error(
                        f"Platform ID {platform_id!r} cannot be empty; skipping "
                        "the platform adapter.",
                    )
                    return

            logger.info(
                "Loading IM platform adapter %s(%s) ...",
                platform_config["type"],
                platform_config["id"],
                extra={
                    "platform_id": platform_config["id"],
                    "platform_type": platform_config["type"],
                },
            )
            match platform_config["type"]:
                case "aiocqhttp":
                    from .sources.aiocqhttp.aiocqhttp_platform_adapter import (
                        AiocqhttpAdapter,  # noqa: F401
                    )
                case "qq_official":
                    from .sources.qqofficial.qqofficial_platform_adapter import (
                        QQOfficialPlatformAdapter,  # noqa: F401
                    )
                case "qq_official_webhook":
                    from .sources.qqofficial_webhook.qo_webhook_adapter import (
                        QQOfficialWebhookPlatformAdapter,  # noqa: F401
                    )
                case "lark":
                    from .sources.lark.lark_adapter import (
                        LarkPlatformAdapter,  # noqa: F401
                    )
                case "dingtalk":
                    from .sources.dingtalk.dingtalk_adapter import (
                        DingtalkPlatformAdapter,  # noqa: F401
                    )
                case "telegram":
                    from .sources.telegram.tg_adapter import (
                        TelegramPlatformAdapter,  # noqa: F401
                    )
                case "wecom":
                    from .sources.wecom.wecom_adapter import (
                        WecomPlatformAdapter,  # noqa: F401
                    )
                case "wecom_ai_bot":
                    from .sources.wecom_ai_bot.wecomai_adapter import (
                        WecomAIBotAdapter,  # noqa: F401
                    )
                case "weixin_official_account":
                    from .sources.weixin_official_account.weixin_offacc_adapter import (
                        WeixinOfficialAccountPlatformAdapter,  # noqa: F401
                    )
                case "discord":
                    from .sources.discord.discord_platform_adapter import (
                        DiscordPlatformAdapter,  # noqa: F401
                    )
                case "misskey":
                    from .sources.misskey.misskey_adapter import (
                        MisskeyPlatformAdapter,  # noqa: F401
                    )
                case "weixin_oc":
                    from .sources.weixin_oc.weixin_oc_adapter import (
                        WeixinOCAdapter,  # noqa: F401
                    )
                case "slack":
                    from .sources.slack.slack_adapter import SlackAdapter  # noqa: F401
                case "satori":
                    from .sources.satori.satori_adapter import (
                        SatoriPlatformAdapter,  # noqa: F401
                    )
                case "line":
                    from .sources.line.line_adapter import (
                        LinePlatformAdapter,  # noqa: F401
                    )
                case "kook":
                    from .sources.kook.kook_adapter import (
                        KookPlatformAdapter,  # noqa: F401
                    )
                case "mattermost":
                    from .sources.mattermost.mattermost_adapter import (
                        MattermostPlatformAdapter,  # noqa: F401
                    )
        except (ImportError, ModuleNotFoundError) as e:
            logger.error(
                f"Failed to load platform adapter {platform_config['type']}: {e}. "
                "Check whether its dependencies are installed. You can install "
                "them from Dashboard -> Logs -> Install Pip Package.",
            )
        except Exception as e:
            logger.error(
                f"Failed to load platform adapter {platform_config['type']}: {e}."
            )

        if platform_config["type"] not in platform_cls_map:
            logger.error(
                f"Platform adapter not found: {platform_config['type']}({platform_config['id']}).",
            )
            return
        cls_type = platform_cls_map[platform_config["type"]]
        platform_id = platform_config["id"]
        inst: Platform = cls_type(platform_config, self.settings, self.event_queue)
        if isinstance(inst, StatefulPlatform):
            inst.persist_state = partial(
                self._persist_platform_state, platform_config, inst.client_self_id
            )
        inst.webhook_config = WebhookConfig.from_config(self.astrbot_config)
        self._inst_map[platform_id] = inst
        self.platform_insts.append(inst)
        self._start_platform_task(
            f"platform_{platform_config['type']}_{platform_config['id']}",
            inst,
        )
        if dispatch_loaded_handlers:
            await self._dispatch_platform_loaded_handlers()

    async def _dispatch_platform_loaded_handlers(self) -> None:
        handlers = star_handlers_registry.get_handlers_by_event_type(
            EventType.OnPlatformLoadedEvent,
        )
        for handler in handlers:
            try:
                plugin = star_map[handler.handler_module_path]
                logger.info(
                    f"hook(on_platform_loaded) -> {plugin.name} - {handler.handler_name}",
                )
                with plugin_scope(plugin.plugin_id):
                    await handler.handler()
            except Exception:
                logger.error(traceback.format_exc())

    async def _task_wrapper(
        self, task: asyncio.Task, platform: Platform | None = None
    ) -> None:
        meta = platform.meta() if platform else None
        platform_id = (meta.id or platform.config.get("id")) if meta else None
        platform_type = meta.name if meta else None
        with log_context(platform_id, platform_type):
            # 设置平台状态为运行中
            if platform:
                platform.status = PlatformStatus.RUNNING

            try:
                await task
            except asyncio.CancelledError:
                if platform:
                    platform.status = PlatformStatus.STOPPED
            except Exception as e:
                error_msg = str(e)
                tb_str = traceback.format_exc()
                logger.error(f"------- Task {task.get_name()} failed: {e}")
                for line in tb_str.split("\n"):
                    logger.error(f"|    {line}")
                logger.error("-------")

                # 记录错误到平台实例
                if platform:
                    platform.record_error(error_msg, tb_str)

    @asynccontextmanager
    async def platform_lifecycle(self, platform_id: str) -> AsyncIterator[None]:
        """Serialize lifecycle operations for one bot.

        Re-entrant for the owning task so a caller holding the lock across a
        wider operation (e.g. deleting a bot, including config removal and
        rollback) can still call terminate_platform()/reload() inside it,
        while other tasks wait for the whole operation to finish.
        """
        task = asyncio.current_task()
        owner = self._bot_lock_owners.get(platform_id)
        if owner is not None and owner[0] is task:
            self._bot_lock_owners[platform_id] = (task, owner[1] + 1)
            try:
                yield
            finally:
                self._bot_lock_owners[platform_id] = (task, owner[1])
            return
        lock = self._bot_locks.setdefault(platform_id, asyncio.Lock())
        await lock.acquire()
        self._bot_lock_owners[platform_id] = (task, 1)
        try:
            yield
        finally:
            del self._bot_lock_owners[platform_id]
            lock.release()
            # Drop idle entries so create/delete cycles with distinct bot
            # IDs do not grow the registry forever. No await between
            # release() and this check, so no new holder can slip in; a
            # queued waiter keeps the entry alive.
            waiters = getattr(lock, "_waiters", None)
            if not lock.locked() and not waiters:
                if self._bot_locks.get(platform_id) is lock:
                    del self._bot_locks[platform_id]

    async def reload(self, platform_config: dict) -> None:
        # Serialize reloads per bot: _terminate_platform() drops the map entry
        # before the old adapter finishes shutting down, so an overlapping
        # reload of the same bot would load a second adapter and orphan one
        # of them. Other bots keep their own lock and are not blocked.
        platform_id = platform_config["id"]
        loaded = False
        async with self.platform_lifecycle(platform_id):
            if self._shutting_down:
                return
            await self._terminate_platform(platform_id)
            if platform_config["enable"]:
                await self.load_platform(
                    platform_config, dispatch_loaded_handlers=False
                )
                loaded = platform_id in self._inst_map
        # Dispatch OnPlatformLoaded handlers without holding the bot lock:
        # a handler may itself call a lifecycle operation for this bot.
        if loaded and not self._shutting_down:
            await self._dispatch_platform_loaded_handlers()
        # 和配置文件保持同步: terminate adapters whose config is gone,
        # taking each stale bot's own lock so cleanup cannot race its reload.
        config_ids = [provider["id"] for provider in self.platforms_config]
        for key in sorted(self._inst_map):
            if key in config_ids:
                continue
            async with self.platform_lifecycle(key):
                if key not in config_ids:
                    await self._terminate_platform(key)

    async def terminate_platform(self, platform_id: str) -> None:
        # Take the same per-bot lock as reload() so deleting or disabling a
        # bot cannot interleave with an in-flight reload of that bot.
        async with self.platform_lifecycle(platform_id):
            await self._terminate_platform(platform_id)

    async def _terminate_platform(self, platform_id: str) -> None:
        inst = self._inst_map.get(platform_id)
        if inst is None:
            return

        async def cleanup() -> None:
            # Shutdown or another reload may have claimed the adapter first.
            if self._inst_map.get(platform_id) is not inst:
                return
            del self._inst_map[platform_id]
            logger.info(f"Attempting to terminate platform adapter {platform_id} ...")
            await self._terminate_inst_and_tasks(inst)

        task = asyncio.create_task(cleanup())
        self._terminating.add(task)
        task.add_done_callback(self._terminating.discard)
        await task

    async def terminate(self, *, concurrent: bool = False) -> None:
        """Shut down all adapters, including the built-in web chat adapter.

        Args:
            concurrent: Start all cleanups together to share the restart deadline.
        """
        self._shutting_down = True
        # A cancelled shutdown releases the lock so a retry can finish the rest.
        async with self._shutdown_lock:
            self._inst_map.clear()
            adapters = self.platform_insts.copy()
            if concurrent:
                # A cancelled reload must not interrupt the other adapters.
                await asyncio.gather(
                    asyncio.gather(*self._terminating, return_exceptions=True),
                    *(self._terminate_inst_and_tasks(inst) for inst in adapters),
                )
            else:
                for inst in adapters:
                    await self._terminate_inst_and_tasks(inst)
                await asyncio.gather(*self._terminating, return_exceptions=True)

    def get_insts(self):
        return self.platform_insts

    def get_all_stats(self) -> dict:
        """获取所有平台的统计信息

        Returns:
            包含所有平台统计信息的字典
        """
        stats_list = []
        total_errors = 0
        running_count = 0
        error_count = 0

        for inst in self.platform_insts:
            try:
                stat = inst.get_stats()
                stats_list.append(stat)
                total_errors += stat.get("error_count", 0)
                if stat.get("status") == PlatformStatus.RUNNING.value:
                    running_count += 1
                elif stat.get("status") == PlatformStatus.ERROR.value:
                    error_count += 1
            except Exception as e:
                # 如果获取统计信息失败，记录基本信息
                logger.warning(f"Failed to get platform statistics: {e}")
                stats_list.append(
                    {
                        "id": getattr(inst, "config", {}).get("id", "unknown"),
                        "type": "unknown",
                        "status": "unknown",
                        "error_count": 0,
                        "last_error": None,
                    }
                )

        return {
            "platforms": stats_list,
            "summary": {
                "total": len(stats_list),
                "running": running_count,
                "error": error_count,
                "total_errors": total_errors,
            },
        }
