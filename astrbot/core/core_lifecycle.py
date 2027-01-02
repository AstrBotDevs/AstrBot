"""Astrbot 核心生命周期管理类, 负责管理 AstrBot 的启动、停止、重启等操作.

该类负责初始化各个组件, 包括 ProviderManager、PlatformManager、ConversationManager、PluginManager、PipelineScheduler、EventBus等。
该类还负责加载和执行插件, 以及处理事件总线的分发。

工作流程:
1. 初始化所有组件
2. 启动事件总线和任务, 所有任务都在这里运行
3. 执行启动完成事件钩子
"""

import asyncio
import os
import threading
import time
import traceback
from asyncio import Queue
from functools import partial
from pathlib import Path

from astrbot.core import logger
from astrbot.core.agent.config_store import AgentConfigStore
from astrbot.core.agent.runtime import AgentRuntime
from astrbot.core.astr_agent_runtime import AstrAgentRuntime
from astrbot.core.astr_agent_runtime.subagents.service import SubAgentService
from astrbot.core.astr_agent_runtime.subagents.store import SubAgentStore
from astrbot.core.astrbot_config_mgr import AstrBotConfigManager
from astrbot.core.config import AstrBotConfig
from astrbot.core.config.default import VERSION
from astrbot.core.conversation_mgr import ConversationManager
from astrbot.core.cron import CronJobManager
from astrbot.core.db import BaseDatabase
from astrbot.core.file_token_service import set_callback_base_provider
from astrbot.core.knowledge_base.kb_mgr import KnowledgeBaseManager
from astrbot.core.log import LogBroker
from astrbot.core.persona_mgr import PersonaManager
from astrbot.core.pipeline.scheduler import PipelineContext, PipelineScheduler
from astrbot.core.platform.button_interaction import (
    configure_button_callback_registry,
)
from astrbot.core.platform.manager import PlatformManager
from astrbot.core.platform_message_history_mgr import PlatformMessageHistoryManager
from astrbot.core.process_restart import restart_process
from astrbot.core.provider.manager import ProviderManager
from astrbot.core.star.context import Context
from astrbot.core.star.star_handler import EventType, star_handlers_registry, star_map
from astrbot.core.star.star_manager import PluginManager
from astrbot.core.storage import sp
from astrbot.core.umop_config_router import UmopConfigRouter
from astrbot.core.updater import AstrBotUpdater
from astrbot.core.utils.event_loop_diagnostics import (
    create_event_loop_diagnostic_tasks,
)
from astrbot.core.utils.llm_metadata import update_llm_metadata
from astrbot.core.utils.metrics import Metric
from astrbot.core.utils.migra_helper import migra
from astrbot.core.utils.pip_installer import PipInstaller
from astrbot.core.utils.plugin_scope import plugin_scope
from astrbot.core.utils.t2i.renderer import HtmlRenderer
from astrbot.core.utils.temp_dir_cleaner import TempDirCleaner
from astrbot.core.utils.trace_store import (
    TraceConfig,
    close_trace_store,
    configure_tracing,
)

from .event_bus import EventBus

PLATFORM_RESTART_TIMEOUT = 10


class AstrBotCoreLifecycle:
    """AstrBot 核心生命周期管理类, 负责管理 AstrBot 的启动、停止、重启等操作.

    该类负责初始化各个组件, 包括 ProviderManager、PlatformManager、ConversationManager、PluginManager、PipelineScheduler、
    EventBus 等。
    该类还负责加载和执行插件, 以及处理事件总线的分发。
    """

    def __init__(
        self, log_broker: LogBroker, db: BaseDatabase, config: AstrBotConfig
    ) -> None:
        self.log_broker = log_broker
        self.astrbot_config = config
        self.db = db

        self.subagents: SubAgentService | None = None
        self.agent_configs = AgentConfigStore(db)
        self.agent_runtimes: dict[str, AgentRuntime] = {}
        self.cron_manager: CronJobManager | None = None
        self.html_renderer: HtmlRenderer | None = None
        self.temp_dir_cleaner: TempDirCleaner | None = None
        self._default_chat_provider_warning_emitted = False

        # 设置代理
        proxy_config = self.astrbot_config.get("http_proxy", "")
        if proxy_config != "":
            os.environ["https_proxy"] = proxy_config
            os.environ["http_proxy"] = proxy_config
            logger.debug(f"Using proxy: {proxy_config}")
            # 设置 no_proxy
            no_proxy_list = self.astrbot_config.get("no_proxy", [])
            os.environ["no_proxy"] = ",".join(no_proxy_list)
        else:
            # Clear system proxy variables to avoid interfering with localhost requests.
            has_system_proxy = "https_proxy" in os.environ or "http_proxy" in os.environ
            if has_system_proxy:
                logger.warning(
                    "System http_proxy/https_proxy environment variables were detected, "
                    "but AstrBot has no proxy configured. Clearing the proxy variables "
                    "and setting no_proxy to localhost,127.0.0.1,::1 so local API "
                    "requests bypass the proxy. Configure http_proxy in AstrBot if a "
                    "proxy is required."
                )
            if "https_proxy" in os.environ:
                del os.environ["https_proxy"]
            if "http_proxy" in os.environ:
                del os.environ["http_proxy"]
            if "no_proxy" in os.environ:
                del os.environ["no_proxy"]
            # Always bypass proxies for loopback addresses used by local APIs.
            os.environ["no_proxy"] = "localhost,127.0.0.1,::1"
            logger.debug("HTTP proxy cleared, no_proxy set to localhost")

    def _warn_about_unset_default_chat_provider(self) -> None:
        if self._default_chat_provider_warning_emitted:
            return

        pm = getattr(self, "provider_manager", None)
        if not pm:
            return

        providers = pm.provider_insts
        if len(providers) == 0:
            return

        default_id = getattr(pm, "default_chat_provider_id", "")
        fallback = pm.curr_provider_inst or providers[0]
        fallback_id = fallback.provider_config.get("id") or "unknown"

        if not default_id:
            if len(providers) <= 1:
                return
            self._default_chat_provider_warning_emitted = True
            logger.warning(
                "Detected %d enabled chat providers but `agent.config.model.provider_id` is empty. "
                "AstrBot will use `%s` as the startup fallback chat provider. "
                "Set a default chat model in the WebUI configuration page to avoid unexpected provider switching.",
                len(providers),
                fallback_id,
            )
            return

        found = any((p.provider_config.get("id") == default_id) for p in providers)
        if not found:
            self._default_chat_provider_warning_emitted = True
            logger.warning(
                "Configured Agent Runner model provider ID `%s` does not match an enabled provider. "
                "AstrBot will use `%s` as the fallback chat provider. "
                "Please check the WebUI configuration page.",
                default_id,
                fallback_id,
            )

    async def initialize(self) -> None:
        """初始化 AstrBot 核心生命周期管理类.

        负责初始化各个组件, 包括 ProviderManager、PlatformManager、ConversationManager、PluginManager、PipelineScheduler、EventBus、AstrBotUpdater等。
        """
        logger.info("AstrBot v" + VERSION)
        await self.db.initialize()
        button_callback_db_path = getattr(self.db, "db_path", None)
        if isinstance(button_callback_db_path, (str, Path)):
            await asyncio.to_thread(
                configure_button_callback_registry, button_callback_db_path
            )
        if sp.db_helper is self.db:
            await sp.initialize()

        # 初始化 UMOP 配置路由器
        self.umop_config_router = UmopConfigRouter(sp=sp)
        await self.umop_config_router.initialize()

        # 初始化 AstrBot 配置管理器
        self.astrbot_config_mgr = AstrBotConfigManager(
            default_config=self.astrbot_config,
            ucr=self.umop_config_router,
            sp=sp,
        )
        await self.astrbot_config_mgr.initialize()
        self.temp_dir_cleaner = TempDirCleaner(
            max_size_getter=lambda: self.astrbot_config_mgr.default_conf.get(
                TempDirCleaner.CONFIG_KEY,
                TempDirCleaner.DEFAULT_MAX_SIZE,
            ),
        )

        # apply migration
        try:
            await migra(
                self.db,
                self.astrbot_config_mgr,
                self.umop_config_router,
                self.astrbot_config_mgr,
            )
        except Exception as e:
            logger.error(f"AstrBot migration failed: {e!s}")
            logger.error(traceback.format_exc())

        # 初始化事件队列
        self.event_queue = Queue()

        # 初始化人格管理器
        self.persona_mgr = PersonaManager(self.db, self.astrbot_config_mgr)
        await self.persona_mgr.initialize()

        # 初始化供应商管理器
        self.provider_manager = ProviderManager(
            self.astrbot_config_mgr,
            self.db,
            self.persona_mgr,
        )

        # 初始化平台管理器
        self.platform_manager = PlatformManager(self.astrbot_config, self.event_queue)

        # 初始化对话管理器
        self.conversation_manager = ConversationManager(
            self.db, self.astrbot_config_mgr
        )

        # 初始化平台消息历史管理器
        self.platform_message_history_manager = PlatformMessageHistoryManager(self.db)

        # 初始化知识库管理器
        self.kb_manager = KnowledgeBaseManager(self.provider_manager)

        # 初始化 CronJob 管理器
        self.cron_manager = CronJobManager(self.db)

        # 初始化提供给插件的上下文
        self.star_context = Context(
            self.event_queue,
            self.astrbot_config,
            self.db,
            self.provider_manager,
            self.platform_manager,
            self.conversation_manager,
            self.platform_message_history_manager,
            self.persona_mgr,
            self.astrbot_config_mgr,
            self.kb_manager,
            self.cron_manager,
            agent_runtimes=self.agent_runtimes,
        )
        self.execution_services = self.star_context.agent._execution
        self.html_renderer = HtmlRenderer(self.astrbot_config.get("t2i_endpoint"))
        try:
            await self.html_renderer.initialize()
            self.star_context.html_renderer = self.html_renderer
            set_callback_base_provider(
                partial(self.astrbot_config.get, "callback_api_base", "")
            )
            Metric.configure(
                disabled=bool(self.astrbot_config.get("disable_metrics", False))
            )
            configure_tracing(TraceConfig.from_config(self.astrbot_config))
            await self._initialize_plugins_and_platforms()
        except (Exception, asyncio.CancelledError):
            await self._close_shared_services()
            raise

    async def _initialize_plugins_and_platforms(self) -> None:
        from astrbot.core.computer.computer_client import initialize_computers

        await initialize_computers(self.astrbot_config_mgr.confs.values())
        self.subagents = SubAgentService(
            SubAgentStore(self.db), self.agent_runtimes, self.agent_configs
        )
        self.star_context.agent.subagents = self.subagents
        runtime = AstrAgentRuntime(self.star_context)
        self.star_context.agent.register_runtime("astrbot", runtime)

        # Plugin imports and dashboard installs must use the same installation lock.
        self.pip_installer = PipInstaller(
            self.astrbot_config.get("pip_install_arg", ""),
            self.astrbot_config.get("pypi_index_url"),
        )
        self.plugin_manager = PluginManager(
            self.star_context, self.astrbot_config, self.pip_installer
        )

        # 扫描、注册插件、实例化插件类
        await self.plugin_manager.reload(background=True)

        # 根据配置实例化各个 Provider
        self._default_chat_provider_warning_emitted = False
        await self.provider_manager.initialize()
        self._warn_about_unset_default_chat_provider()

        await self.kb_manager.initialize()
        from astrbot.core.db.migration.migra_session_overrides import (
            migrate_session_overrides,
        )

        await migrate_session_overrides(self.astrbot_config_mgr, self.db)

        # 初始化消息事件流水线调度器
        self.pipeline_scheduler_mapping = await self.load_pipeline_scheduler()

        # 初始化更新器
        self.astrbot_updater = AstrBotUpdater()

        # 初始化事件总线
        self.event_bus = EventBus(
            self.event_queue,
            self.pipeline_scheduler_mapping,
            self.astrbot_config_mgr,
        )

        # 记录启动时间
        self.start_time = int(time.time())

        # 初始化当前任务列表
        self.curr_tasks: list[asyncio.Task] = []

        # 根据配置实例化各个平台适配器
        await self.platform_manager.initialize()

        await self.subagents.start(self.star_context)

        # 初始化关闭控制面板的事件
        self.dashboard_shutdown_event = asyncio.Event()

        asyncio.create_task(update_llm_metadata())

    def _load(self) -> None:
        """加载事件总线和任务并初始化."""
        # 创建一个异步任务来执行事件总线的 dispatch() 方法
        # dispatch是一个无限循环的协程, 从事件队列中获取事件并处理
        event_bus_task = asyncio.create_task(
            self.event_bus.dispatch(),
            name="event_bus",
        )
        cron_task = None
        if self.cron_manager:
            cron_task = asyncio.create_task(
                self.cron_manager.start(self.star_context),
                name="cron_manager",
            )
        temp_dir_cleaner_task = None
        if self.temp_dir_cleaner:
            temp_dir_cleaner_task = asyncio.create_task(
                self.temp_dir_cleaner.run(),
                name="temp_dir_cleaner",
            )
        diagnostic_tasks = create_event_loop_diagnostic_tasks()

        # 把插件中注册的所有协程函数注册到事件总线中并执行
        extra_tasks = []
        for task in self.star_context._register_tasks:
            extra_tasks.append(asyncio.create_task(task, name=task.__name__))  # type: ignore

        tasks_ = [
            event_bus_task,
            *diagnostic_tasks,
            *(extra_tasks if extra_tasks else []),
        ]
        if cron_task:
            tasks_.append(cron_task)
        if temp_dir_cleaner_task:
            tasks_.append(temp_dir_cleaner_task)
        for task in tasks_:
            self.curr_tasks.append(
                asyncio.create_task(self._task_wrapper(task), name=task.get_name()),
            )

        self.start_time = int(time.time())

    async def _task_wrapper(self, task: asyncio.Task) -> None:
        """异步任务包装器, 用于处理异步任务执行中出现的各种异常.

        Args:
            task (asyncio.Task): 要执行的异步任务

        """
        try:
            await task
        except asyncio.CancelledError:
            pass  # 任务被取消, 静默处理
        except Exception as e:
            # 获取完整的异常堆栈信息, 按行分割并记录到日志中
            logger.error(f"------- 任务 {task.get_name()} 发生错误: {e}")
            for line in traceback.format_exc().split("\n"):
                logger.error(f"|    {line}")
            logger.error("-------")

    async def start(self) -> None:
        """启动 AstrBot 核心生命周期管理类.

        用load加载事件总线和任务并初始化, 执行启动完成事件钩子
        """
        self._load()
        logger.info("AstrBot started.")

        # Take the snapshot without yielding. Late native consumers run this hook
        # when their SDK dependencies have finished starting.
        self.plugin_manager.core_started = True
        handlers = star_handlers_registry.get_handlers_by_event_type(
            EventType.OnAstrBotLoadedEvent,
        )
        for handler in handlers:
            try:
                plugin = star_map[handler.handler_module_path]
                logger.info(
                    f"hook(on_astrbot_loaded) -> {plugin.name} - {handler.handler_name}",
                )
                with (
                    plugin_scope(plugin.plugin_id),
                    self.star_context.service._lifecycle(),
                ):
                    await handler.handler()
            except asyncio.CancelledError:
                raise
            except BaseException:
                logger.error(traceback.format_exc())

        # 同时运行curr_tasks中的所有任务
        await asyncio.gather(*self.curr_tasks, return_exceptions=True)

    async def _close_shared_services(self) -> None:
        from astrbot.core.computer.computer_client import shutdown_computers

        services = getattr(self, "execution_services", None)
        if services is not None:
            await services.close()
        else:
            await shutdown_computers()
        set_callback_base_provider(None)
        Metric.configure(disabled=True)
        await asyncio.to_thread(close_trace_store)
        if self.html_renderer is None:
            return
        try:
            await self.html_renderer.close()
        except Exception as e:
            logger.warning(f"Failed to close html_renderer cleanly: {e}")
        finally:
            self.html_renderer = None

    async def stop(self) -> None:
        """停止 AstrBot 核心生命周期管理类, 取消所有当前任务并终止各个管理器."""
        await self.plugin_manager.cancel_pending_starts()
        if self.temp_dir_cleaner:
            await self.temp_dir_cleaner.stop()

        # 请求停止所有正在运行的异步任务
        for task in self.curr_tasks:
            task.cancel()

        if event_bus := getattr(self, "event_bus", None):
            await event_bus.close()

        if self.cron_manager:
            await self.cron_manager.shutdown()

        context = getattr(self, "star_context", None)
        if isinstance(context, Context):
            await context.agent.close()
        if self.subagents is not None:
            await self.subagents.close()

        for plugin in self.plugin_manager.context.get_all_stars():
            try:
                await self.plugin_manager._terminate_plugin(plugin)
            except Exception as e:
                logger.warning(traceback.format_exc())
                logger.warning(
                    f"插件 {plugin.name} 未被正常终止 {e!s}, 可能会导致资源泄露等问题。",
                )

        if isinstance(context, Context):
            await context.service._drain_components()

        await self.provider_manager.terminate()
        await self.platform_manager.terminate()
        await self.kb_manager.terminate()
        if sp.db_helper is self.db:
            await sp.close()
        self.dashboard_shutdown_event.set()

        # 再次遍历curr_tasks等待每个任务真正结束
        for task in self.curr_tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception as e:
                logger.error(f"任务 {task.get_name()} 发生错误: {e}")

        await self._close_shared_services()

        # 释放数据库引擎连接池
        await self.db.chat_usage_writer.close()
        try:
            await self.db.engine.dispose()
        except Exception as e:
            logger.warning(f"释放数据库引擎失败: {e}")

    async def restart(self) -> None:
        """重启 AstrBot 核心生命周期管理类, 终止各个管理器并重新加载平台实例"""
        if manager := getattr(self, "plugin_manager", None):
            await manager.cancel_pending_starts()
        if event_bus := getattr(self, "event_bus", None):
            await event_bus.close()
        context = getattr(self, "star_context", None)
        if isinstance(context, Context):
            await context.agent.close()
        if self.subagents is not None:
            await self.subagents.close()
        await self.provider_manager.terminate()
        # An adapter can block in server.wait_closed() even after cancellation.
        # Bound only process restarts, where a new process will own the sockets.
        shutdown = asyncio.create_task(self.platform_manager.terminate(concurrent=True))
        try:
            done, _ = await asyncio.wait({shutdown}, timeout=PLATFORM_RESTART_TIMEOUT)
            if done:
                shutdown.result()
            else:
                logger.warning(
                    "Platform shutdown timed out after %s seconds. Continuing restart.",
                    PLATFORM_RESTART_TIMEOUT,
                )
        finally:
            if not shutdown.done():
                shutdown.cancel()
                # Observe late failures without waiting for cancellation to finish.
                shutdown.add_done_callback(
                    lambda task: None if task.cancelled() else task.exception()
                )
        await self.kb_manager.terminate()
        await self._close_shared_services()
        if sp.db_helper is self.db:
            await sp.close()
        self.dashboard_shutdown_event.set()
        await self.db.chat_usage_writer.close()
        threading.Thread(
            target=restart_process,
            name="restart",
            daemon=True,
        ).start()

    def load_platform(self) -> list[asyncio.Task]:
        """加载平台实例并返回所有平台实例的异步任务列表"""
        tasks = []
        platform_insts = self.platform_manager.get_insts()
        for platform_inst in platform_insts:
            tasks.append(
                asyncio.create_task(
                    platform_inst.run(),
                    name=f"{platform_inst.meta().id}({platform_inst.meta().name})",
                ),
            )
        return tasks

    async def load_pipeline_scheduler(self) -> dict[str, PipelineScheduler]:
        """加载消息事件流水线调度器.

        Returns:
            dict[str, PipelineScheduler]: 平台 ID 到流水线调度器的映射

        """
        mapping = {}
        for conf_id, ab_config in self.astrbot_config_mgr.confs.items():
            scheduler = PipelineScheduler(
                PipelineContext(
                    ab_config,
                    self.plugin_manager,
                    conf_id,
                    self.db,
                    agent_runtimes=self.agent_runtimes,
                ),
            )
            await scheduler.initialize()
            mapping[conf_id] = scheduler
        return mapping

    async def reload_pipeline_scheduler(self, conf_id: str) -> None:
        """重新加载消息事件流水线调度器.

        Returns:
            dict[str, PipelineScheduler]: 平台 ID 到流水线调度器的映射

        """
        ab_config = self.astrbot_config_mgr.confs.get(conf_id)
        if not ab_config:
            raise ValueError(f"配置文件 {conf_id} 不存在")
        scheduler = PipelineScheduler(
            PipelineContext(
                ab_config,
                self.plugin_manager,
                conf_id,
                self.db,
                agent_runtimes=self.agent_runtimes,
            ),
        )
        await scheduler.initialize()
        self.pipeline_scheduler_mapping[conf_id] = scheduler
