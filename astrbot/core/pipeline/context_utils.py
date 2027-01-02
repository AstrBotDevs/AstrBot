import asyncio
import inspect
import traceback
import typing as T
from contextlib import aclosing

from astrbot import logger
from astrbot.core.message.interactive_ui import ViewResult, emit_view
from astrbot.core.message.message_event_result import CommandResult, MessageEventResult
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.star.star import star_map
from astrbot.core.star.star_handler import (
    EventType,
    StarHandlerMetadata,
    plugin_for_handler_module,
    star_handlers_registry,
)
from astrbot.core.utils.plugin_scope import PluginInvocation, plugin_id_for_callback


async def call_handler(
    event: AstrMessageEvent,
    handler: StarHandlerMetadata
    | T.Callable[..., T.Awaitable[T.Any] | T.AsyncGenerator[T.Any, None]],
    *args,
    **kwargs,
) -> T.AsyncGenerator[T.Any, None]:
    """Call a registered handler or standalone callback and apply its results.

    Args:
        event: Incoming message.
        handler: Core metadata carrying the owning plugin, or a standalone callback.
        *args: Additional handler arguments.
        **kwargs: Parsed command arguments.

    Yields:
        Control after each result, forwarding values handled by later stages.
    """
    if callable(handler):
        module = getattr(getattr(handler, "func", handler), "__module__", "")
    else:
        module = handler.handler_module_path
        handler = handler.handler
    ready_to_call = None  # 一个协程或者异步生成器

    try:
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
        # Closing the pipeline must also close a suspended Runner invocation.
        async with aclosing(ready_to_call):
            async for ret in ready_to_call:
                # 这里逐步执行异步生成器, 对于每个 yield 返回的 ret, 执行下面的代码
                # 返回值只能是 MessageEventResult 或者 None（无返回值）
                _has_yielded = True
                if isinstance(ret, ViewResult) and ret.name is not None:
                    await emit_view(event, module, ret)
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
    elif inspect.iscoroutine(ready_to_call):
        # 如果只是一个协程, 直接执行
        ret = await ready_to_call
        if isinstance(ret, ViewResult) and ret.name is not None:
            await emit_view(event, module, ret)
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
    _handlers: T.Sequence[StarHandlerMetadata] | None = None,
    **kwargs,
) -> bool:
    """Invoke plugin hooks and record changes to this execution's working context.

    Args:
        event: Message used to select eligible plugin handlers.
        hook_type: Hook to dispatch.
        *args: Positional arguments passed to plugin handlers.
        context_observer: Host callback observing working history before and after hooks.
        _handlers: Already selected handlers for independently consumed streams.
        **kwargs: Keyword arguments passed to plugin handlers.

    Returns:
        Whether a plugin stopped event propagation.
    """
    handlers = _handlers
    if handlers is None:
        handlers = star_handlers_registry.get_handlers_by_event_type(
            hook_type, plugins_name=event.plugins_name
        )
    if handlers and context_observer is not None:
        context_observer("unknown")
    try:
        for handler in handlers:
            plugin = plugin_for_handler_module(handler.handler_module_path, star_map)
            plugin_name = plugin.name if plugin else handler.handler_module_path
            plugin_display_name = plugin.display_name if plugin else None
            handler_category = (
                "llm_tool" if hook_type == EventType.OnCallingFuncToolEvent else "hook"
            )
            plugin_id = (
                plugin.plugin_id
                if plugin
                else plugin_id_for_callback(
                    handler.handler, handler.handler_module_path
                )
            )
            call = PluginInvocation(plugin_id, handler.handler_name, plugin)
            event.trace.record(
                "handler_start",
                kind="plugin_handler",
                invocation_id=call.id,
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
                with call, call.scope():
                    await handler.handler(event, *args, **kwargs)
            except BaseException as exc:
                cancelled = isinstance(exc, asyncio.CancelledError | GeneratorExit)
                if not cancelled:
                    logger.error(
                        traceback.format_exc(), extra={"plugin_name": plugin_name}
                    )
                event.trace.record(
                    "handler_end",
                    kind="plugin_handler",
                    invocation_id=call.id,
                    status="cancelled" if cancelled else "error",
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
                    invocation_id=call.id,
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
