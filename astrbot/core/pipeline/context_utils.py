import inspect
import traceback
import typing as T

from astrbot import logger
from astrbot.core.message.interactive_ui import ViewResult, emit_view
from astrbot.core.message.message_event_result import CommandResult, MessageEventResult
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.star.star import star_map
from astrbot.core.star.star_handler import EventType, star_handlers_registry
from astrbot.core.utils.media_utils import EventMediaStore
from astrbot.core.utils.plugin_scope import plugin_id_for_callback, plugin_scope


async def prepare_handler_media(event: AstrMessageEvent) -> None:
    """Preserve local image and WAV fields before a native callback sees them.

    Args:
        event: Event with optional deferred preprocessing. Parallel tools may be
            the first consumers of the same event.
    """
    media = getattr(event, "_media", None)
    if not isinstance(media, EventMediaStore) or media.pending_localization is None:
        return

    # PipelineContext imports the handler utilities during stage registration.
    from .preprocess_stage.stage import PreProcessStage

    lock = media.pending_localization
    async with lock:
        if media.pending_localization is lock:
            await PreProcessStage.localize_for_handlers(event)
            media.pending_localization = None


async def call_handler(
    event: AstrMessageEvent,
    handler: T.Callable[..., T.Awaitable[T.Any] | T.AsyncGenerator[T.Any, None]],
    *args,
    **kwargs,
) -> T.AsyncGenerator[T.Any, None]:
    """执行事件处理函数并处理其返回结果

    该方法负责调用处理函数并处理不同类型的返回值。它支持两种类型的处理函数:
    1. 异步生成器: 实现洋葱模型，每次 yield 都会将控制权交回上层
    2. 协程: 执行一次并处理返回值

    Args:
        event (AstrMessageEvent): 事件对象
        handler (Awaitable): 事件处理函数

    Returns:
        AsyncGenerator[None, None]: 异步生成器，用于在管道中传递控制流

    """
    ready_to_call = None  # 一个协程或者异步生成器

    trace_ = None

    try:
        await prepare_handler_media(event)
        ready_to_call = handler(event, *args, **kwargs)
    except TypeError:
        logger.error(
            "Plugin Handler arguments do not match its definition.",
            exc_info=True,
        )

    if not ready_to_call:
        return

    if inspect.isasyncgen(ready_to_call):
        _has_yielded = False
        try:
            async for ret in ready_to_call:
                # 这里逐步执行异步生成器, 对于每个 yield 返回的 ret, 执行下面的代码
                # 返回值只能是 MessageEventResult 或者 None（无返回值）
                _has_yielded = True
                if isinstance(ret, ViewResult) and ret.name is not None:
                    await emit_view(
                        event, getattr(handler, "func", handler).__module__, ret
                    )
                    if not event.platform_meta.support_ui_interaction:
                        event.set_result(event.plain_result(ret.text))
                    yield
                    continue
                if isinstance(ret, MessageEventResult | CommandResult):
                    # 如果返回值是 MessageEventResult, 设置结果并继续
                    event.set_result(ret)
                    yield
                else:
                    # 如果返回值是 None, 则不设置结果并继续
                    # 继续执行后续阶段
                    yield ret
            if not _has_yielded:
                # 如果这个异步生成器没有执行到 yield 分支
                yield
        except Exception as e:
            logger.error(f"Previous Error: {trace_}")
            raise e
    elif inspect.iscoroutine(ready_to_call):
        # 如果只是一个协程, 直接执行
        ret = await ready_to_call
        if isinstance(ret, ViewResult) and ret.name is not None:
            await emit_view(event, getattr(handler, "func", handler).__module__, ret)
            if not event.platform_meta.support_ui_interaction:
                event.set_result(event.plain_result(ret.text))
            yield
            return
        if isinstance(ret, MessageEventResult | CommandResult):
            event.set_result(ret)
            yield
        else:
            yield ret


async def call_event_hook(
    event: AstrMessageEvent,
    hook_type: EventType,
    *args,
    context_observer: T.Callable[[str], None] | None = None,
    **kwargs,
) -> bool:
    """Invoke plugin hooks and record changes to this execution's working context.

    Args:
        event: Message used to select eligible plugin handlers.
        hook_type: Hook to dispatch.
        *args: Positional arguments passed to plugin handlers.
        context_observer: Host callback observing working history before and after hooks.
        **kwargs: Keyword arguments passed to plugin handlers.

    Returns:
        Whether a plugin stopped event propagation.
    """
    handlers = star_handlers_registry.get_handlers_by_event_type(
        hook_type,
        plugins_name=event.plugins_name,
    )
    if handlers and context_observer is not None:
        context_observer("unknown")
    try:
        for handler in handlers:
            plugin = star_map.get(handler.handler_module_path)
            plugin_name = plugin.name if plugin else handler.handler_module_path
            plugin_display_name = plugin.display_name if plugin else None
            handler_category = (
                "llm_tool" if hook_type == EventType.OnCallingFuncToolEvent else "hook"
            )
            event.trace.record(
                "handler_start",
                kind="plugin_handler",
                status="running",
                plugin=plugin_name,
                plugin_display_name=plugin_display_name or plugin_name,
                handler=handler.handler_name,
                handler_full_name=handler.handler_full_name,
                handler_type=handler.event_type.name,
                handler_category=handler_category,
                hook=hook_type.name,
            )
            try:
                assert inspect.iscoroutinefunction(handler.handler)
                logger.debug(
                    f"hook({hook_type.name}) -> {plugin_name} - {handler.handler_name}",
                )
                plugin_id = (
                    plugin.plugin_id
                    if plugin
                    else plugin_id_for_callback(
                        handler.handler, handler.handler_module_path
                    )
                )
                await prepare_handler_media(event)
                with plugin_scope(plugin_id):
                    await handler.handler(event, *args, **kwargs)
            except BaseException as exc:
                logger.error(traceback.format_exc(), extra={"plugin_name": plugin_name})
                event.trace.record(
                    "handler_end",
                    kind="plugin_handler",
                    status="error",
                    plugin=plugin_name,
                    plugin_display_name=plugin_display_name or plugin_name,
                    handler=handler.handler_name,
                    handler_full_name=handler.handler_full_name,
                    handler_type=handler.event_type.name,
                    handler_category=handler_category,
                    hook=hook_type.name,
                )
                if not isinstance(exc, Exception):
                    raise
            else:
                event.trace.record(
                    "handler_end",
                    kind="plugin_handler",
                    status="success",
                    plugin=plugin_name,
                    plugin_display_name=plugin_display_name or plugin_name,
                    handler=handler.handler_name,
                    handler_full_name=handler.handler_full_name,
                    handler_type=handler.event_type.name,
                    handler_category=handler_category,
                    hook=hook_type.name,
                )

            if event.is_stopped() and hook_type != EventType.OnAgentDoneEvent:
                logger.info(
                    f"{plugin_name} - {handler.handler_name} stopped event propagation.",
                )
                return True

        return event.is_stopped()

    finally:
        if handlers and context_observer is not None:
            context_observer("plugin")
