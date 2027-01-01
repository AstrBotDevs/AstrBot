# 等待用户回复

<!--@include: ../../_shared/session-control.md#intro-->

先在 [`metadata.yaml`](./plugin-metadata.md#capabilities) 中申请等待消息的 `message.wait` 权限。`session.ask()` 会主动发送问题，还需要 `message.send`。

```yaml
capabilities:
  required:
    - id: message.wait
    - id: message.send
```

```python
from astrbot_plugin import MessageEvent, SenderSessionFilter, Star, on


class HelloPlugin(Star):
    @on.command("choose")
    async def choose(self, event: MessageEvent):
        async with self.context.sessions.wait(
            event, filter=SenderSessionFilter()
        ) as session:
            try:
                reply = await session.ask("Tea or coffee?", timeout=30)
            except TimeoutError:
                return event.plain_result("Time is up.")

        choice = reply.get_message_str().strip().casefold()
        if choice not in {"tea", "coffee"}:
            return event.plain_result("Please try /choose again.")
        return event.plain_result(f"You chose {choice}.")
```

进入 `async with` 时开始监听，离开代码块时自动解除等待。`reply` 是后续消息的快照，可以读取内容。请通过原事件 `event` 返回结果，因为快照不能调用即时回复。

<!--@include: ../../_shared/session-control.md#match-->

通常直接使用内置过滤器即可。它们都从 `astrbot_plugin` 导入。

| `wait` 的参数 | 哪些消息会匹配 |
| --- | --- |
| 省略 `filter` 或传 `filter=DefaultSessionFilter()` | 同一平台实例、会话类型和会话 ID |
| `filter=SenderSessionFilter()` | 上述条件相同，且发送者 ID 也相同 |

如果还希望发送者的角色保持不变，可以自定义过滤器。把下面的类放在 `HelloPlugin` 前，将 `filter=SenderSessionFilter()` 换成 `filter=SameRoleFilter()`。

```python
from astrbot_plugin import MessageEvent, SenderSessionFilter, SessionFilter


class SameRoleFilter(SessionFilter):
    umo_scoped = True

    def filter(self, event: MessageEvent) -> str:
        key = SenderSessionFilter().filter(event)
        return f"{key}:{event.message.role.value}"
```

自定义过滤器在 Runner 内执行。它为发起消息和候选回复分别生成一个字符串，两个字符串相同才会匹配。只有在过滤器不会跨会话匹配时，才设置 `umo_scoped = True`，让主机提前排除其他会话。

<span id="只接收下一条消息"></span>

## 只接收下一条消息 {#next}

如果已经给过提示，在 `async def` 指令处理方法中用 `session.next()` 即可。保留上面的 `SenderSessionFilter` 导入。这个片段只需 `message.wait` 权限。

```python
async with self.context.sessions.wait(
    event, filter=SenderSessionFilter(), timeout=30
) as session:
    try:
        reply = await session.next()
    except TimeoutError:
        return event.plain_result("Time is up.")
return event.plain_result(f"Received: {reply.get_message_str()}")
```

<!--@include: ../../_shared/session-control.md#turns-->

- 默认每轮等待 60 秒。可以在 `wait` 上设置正数秒数，或在某次 `next`、`ask` 中用 `timeout` 覆盖。多轮交互可以在同一代码块里继续调用。
- 匹配并成功交付给等待器的消息会停止传播。避免为同一个会话键同时发起多个等待。同一插件重新注册会替换旧等待，其他插件已占用同一个键时会抛出 `Conflict`。

在同一个 `async with` 中重复等待，就能处理多轮交互。下面的例子演示如何在每次答复后重新计时。将它放进指令处理器中，需要 `message.wait` 和 `message.send`。

```python
async with self.context.sessions.wait(
    event, filter=SenderSessionFilter(), timeout=60
) as session:
    try:
        first = await session.ask("Tea or coffee?")
        choice = first.get_message_str().strip().casefold()
        if choice not in {"tea", "coffee"}:
            return event.plain_result("Order cancelled.")
        answer = await session.ask(f"Confirm {choice}? Reply yes.", timeout=15)
    except TimeoutError:
        return event.plain_result("Order expired.")

if answer.get_message_str().strip().casefold() != "yes":
    return event.plain_result("Order cancelled.")
return event.plain_result(f"Ordered {choice}.")
```
