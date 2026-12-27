# 等待用户回复

用 `self.context.sessions.wait()` 在同一个处理器中等待下一条消息。它适合问答、确认等短交互。需要读取模型对话历史时，请看[会话与对话](./ai/conversations.md)。

## 在群聊中只等发起人

发送 `/choose`，机器人会问你想喝茶还是咖啡。30 秒内发送 `tea` 或 `coffee` 就能看到选择结果。`SenderSessionFilter()` 要求会话和发送者都匹配，因此同群其他人的消息不会替你作答。

将权限合并到[最小实例](./simple.md)的 `metadata.yaml`，再替换 `main.py`。等待消息需要 `message.wait`。`session.ask()` 会主动发送问题，还需要 `message.send`。

```yaml
capabilities:
  required:
    - id: message.wait
    - id: message.send
```

```python
from astrbot_plugin import MessageEvent, SenderSessionFilter, Star, on


class Main(Star):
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

## 只接收下一条消息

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

- 省略 `filter` 时，默认按 `event.umo` 匹配，同一群里的其他人也可以回复。
- 默认每轮等待 60 秒。可以在 `wait` 上设置正数秒数，或在某次 `next`、`ask` 中用 `timeout` 覆盖。多轮交互可以在同一代码块里继续调用。
- 匹配并成功交付给等待器的消息会停止传播。避免为同一个会话键同时发起多个等待。同一插件重新注册会替换旧等待，其他插件已占用同一个键时会抛出 `Conflict`。

[查看会话过滤器和等待 API](https://astrbotdevs.github.io/astrbot-plugin-sdk/ref/sessions/)
