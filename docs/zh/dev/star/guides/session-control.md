# 等待用户回复

<!--@include: ../../_shared/session-control.md#intro-->

```python
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Star
from astrbot.api.util import SessionController, SessionFilter, session_waiter


class SenderFilter(SessionFilter):
    def filter(self, event: AstrMessageEvent) -> str:
        return f"{event.unified_msg_origin}:{event.get_sender_id()}"


class HelloPlugin(Star):
    @filter.command("choose")
    async def choose(self, event: AstrMessageEvent):
        @session_waiter(timeout=30)
        async def accept(controller: SessionController, reply: AstrMessageEvent):
            choice = reply.get_message_str().strip().casefold()
            if choice in {"tea", "coffee"}:
                text = f"You chose {choice}."
            else:
                text = "Please try /choose again."
            await reply.send(reply.plain_result(text))
            controller.stop()

        yield event.plain_result("Tea or coffee?")
        try:
            await accept(event, session_filter=SenderFilter())
        except TimeoutError:
            yield event.plain_result("Time is up.")
        finally:
            event.stop_event()
```

`@session_waiter` 从 v3.4.36 开始可用。v4.30.0 之前请从 `astrbot.core.utils.session_waiter` 导入等待器相关类型。回调中的 `reply` 是新收到的事件，在回调里用 `await reply.send(...)` 回复。

<span id="自定义会话-id-算子"></span>

<!--@include: ../../_shared/session-control.md#match-->

`SessionFilter.filter()` 为发起消息和后续消息生成键，键相同才匹配。要让群中所有人参与，即使开启了隔离对话，也可以将上例中的 `SenderFilter` 换成下面的 `GroupFilter`。

```python
class GroupFilter(SessionFilter):
    def filter(self, event: AstrMessageEvent) -> str:
        group_id = event.get_group_id()
        if group_id:
            return f"{event.get_platform_id()}:group:{group_id}"
        return event.unified_msg_origin
```

<span id="只接收下一条消息"></span>

## 只接收下一条消息 {#next}

如果已经发过提示，可以省略示例中的第一条 `yield`。调用 `await accept(event, session_filter=SenderFilter())` 才会注册等待器。回调中调用 `controller.stop()` 后，指令处理器会继续执行。

<span id="sessioncontroller"></span>

<!--@include: ../../_shared/session-control.md#turns-->

在回调中用 `SessionController` 控制等待时间。只从回调返回会继续等候，原来的倒计时仍然生效。

- `controller.keep(timeout=60, reset_timeout=True)` 重新计时，非正数会立即结束会话。
- `controller.keep(timeout=10)` 在剩余时间上增加 10 秒，也可以用负数缩短时间。
- `controller.stop()` 结束等待。超时则在调用等待器的位置抛出 `TimeoutError`。
- 使用 `@session_waiter(record_history_chains=True)` 时，`controller.get_history_chains()` 返回已收到的历史消息链。
