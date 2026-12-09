
# 会话控制

> 大于等于 v3.4.36

为什么需要会话控制？考虑一个 成语接龙 插件，某个/群用户需要和机器人进行多次对话，而不是一次性的指令。这时候就需要会话控制。

```txt
用户: /成语接龙
机器人: 请发送一个成语
用户: 一马当先
机器人: 先见之明
用户: 明察秋毫
...
```

AstrBot 提供了开箱即用的会话控制功能：

后续输入由核心消息管道分发，不再依赖内置插件原来的 `handle_session_control_agent` 处理器。匹配到有效等待会话的消息无需再次 @ 机器人或添加唤醒前缀；经过白名单、会话开关、限流、内容安全检查及预处理后，`ProcessStage` 会先将其交给等待回调。被接管的消息不会继续触发普通插件或 Agent，`@session_waiter` 的用法保持不变。

导入：

```py
import astrbot.api.message_components as Comp
# AstrBot v4.30.0 之前的导入方式：
# from astrbot.core.utils.session_waiter import session_waiter, SessionController
from astrbot.api.util import (
    session_waiter,
    SessionController,
)
```

handler 内的代码可以如下：

```python
from astrbot.api.event import filter, AstrMessageEvent


@filter.command("成语接龙")
async def handle_empty_mention(self, event: AstrMessageEvent):
    """成语接龙具体实现"""
    try:
        yield event.plain_result("请发送一个成语~")

        # 具体的会话控制器使用方法
        @session_waiter(
            timeout=60, record_history_chains=False
        )  # 注册一个会话控制器，设置超时时间为 60 秒，不记录历史消息链
        async def empty_mention_waiter(
            controller: SessionController, event: AstrMessageEvent
        ):
            idiom = event.message_str  # 用户发来的成语，假设是 "一马当先"

            if idiom == "退出":  # 假设用户想主动退出成语接龙，输入了 "退出"
                await event.send(event.plain_result("已退出成语接龙~"))
                controller.stop()  # 停止会话控制器，会立即结束。
                return

            if len(idiom) != 4:  # 假设用户输入的不是4字成语
                await event.send(
                    event.plain_result("成语必须是四个字的呢~")
                )  # 发送回复，不能使用 yield
                return
                # 退出当前方法，不执行后续逻辑，但此会话并未中断，后续的用户输入仍然会进入当前会话

            # ...
            message_result = event.make_result()
            message_result.chain = [
                Comp.Plain("先见之明")
            ]  # import astrbot.api.message_components as Comp
            await event.send(message_result)  # 发送回复，不能使用 yield

            controller.keep(
                timeout=60, reset_timeout=True
            )  # 重置超时时间为 60s，如果不重置，则会继续之前的超时时间计时。

            # controller.stop() # 停止会话控制器，会立即结束。
            # 如果记录了历史消息链，可以通过 controller.get_history_chains() 获取历史消息链

        try:
            await empty_mention_waiter(event)
        except TimeoutError as _:  # 当超时后，会话控制器会抛出 TimeoutError
            yield event.plain_result("你超时了！")
        except Exception as e:
            yield event.plain_result("发生错误，请联系管理员: " + str(e))
        finally:
            event.stop_event()
    except Exception as e:
        self.logger.error("handle_empty_mention error: %s", e)
```

当激活会话控制器后，该发送人之后发送的消息会首先经过上面你定义的 `empty_mention_waiter` 函数处理，直到会话控制器被停止或者超时。

> [!WARNING]
> **装饰器与返回值注意点**：
> - `@session_waiter` 只能装饰 **2 参数** 异步函数 `(controller, event)`（通常作为 handler 内部闭包定义）；**不能直接装饰带 `self` 的类方法**，否则 `self` 会被误当成 `event` 传入。
> - `await waiter_fn(event)` 会忽略多余参数且**恒返回 `None`**；如需把多轮收集的结果传回外层 handler，请写入外层闭包变量（`nonlocal` 或可变容器）。

## SessionController

用于开发者控制这个会话是否应该结束，并且可以拿到历史消息链。

- `keep(timeout: float = 0, reset_timeout: bool = False)`：保持这个会话。
  - `timeout`（`float`，默认 `0`）：续期时长（秒）。**如果只写 `controller.keep(reset_timeout=True)` 而不传 `timeout > 0`，会话会立刻结束**。
  - `reset_timeout`（`bool`）：为 `True` 时将超时重置为 `timeout`（须 `> 0`，否则立即停止）；为 `False` 时在剩余超时基础上累加 `timeout`（可为负）。
- `stop(error: Exception | None = None)`：结束这个会话；若传入 `error`，外层 `await waiter_fn(event)` 会重抛该异常（回调内未捕获的异常同样会结束会话并向外抛出）。
- `get_history_chains() -> list[list[Comp.BaseMessageComponent]]`：获取历史消息链。

## 自定义会话 ID 算子

默认情况下（`DefaultSessionFilter`），会话控制器以 **`event.unified_msg_origin`** 作为会话标识。如果希望自定义归组规则——例如在开启「隔离对话」的情况下仍将整个群视为同一会话，或按 `sender_id` 单独区分群内每个用户——可以继承 `SessionFilter` 并传入 `session_filter`：

```py
import astrbot.api.message_components as Comp
# AstrBot v4.30.0 之前的导入方式：
# from astrbot.core.utils.session_waiter import session_waiter, SessionFilter, SessionController
from astrbot.api.util import (
    session_waiter,
    SessionFilter,
    SessionController,
)


# 沿用上面的 handler
# ...
class GroupSessionFilter(SessionFilter):
    def filter(self, event: AstrMessageEvent) -> str:
        gid = event.get_group_id()
        if gid:
            # 务必包含 platform_id，避免不同消息平台间的群号撞键
            return f"{event.get_platform_id()}:group:{gid}"
        return event.unified_msg_origin


await empty_mention_waiter(
    event, session_filter=GroupSessionFilter()
)  # 这里传入 session_filter
# ...
```

> [!WARNING]
> 会话等待表（`USER_SESSIONS`）是**跨所有插件与所有平台共享的全局字典**。同一会话键若被启动第二个等待器，会静默覆盖前者（导致前者一直阻塞到超时）。自定义 `SessionFilter.filter()` 时务必包含 `event.get_platform_id()`，且切勿返回空字符串 `""`。

这样之后，当群内一个用户发送消息后，会话控制器会将这个群作为一个会话，群内其他用户发送的消息也会被认为是同一个会话。

甚至，可以使用这个特性来让群内组队！
