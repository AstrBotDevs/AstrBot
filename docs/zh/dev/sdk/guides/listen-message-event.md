# 事件处理

<!--@include: ../../_shared/listen-message-event.md#event-->

<span id="从事件读取数据"></span>

`MessageEvent` 是 Core 为本次调用提供的消息快照。它包含处理消息所需的字段，原生平台对象留在 Core 进程中。

| 信息 | 读取方式 |
| --- | --- |
| 发送者 ID、昵称、角色 | `event.message.sender.id`、`event.message.sender.name`、`event.message.role` |
| 消息 ID、时间、类型 | `event.message.id`、`event.message.timestamp`、`event.message.type` |
| 处理过的文本、消息链 | `event.get_message_str()`、`event.message.chain` |
| 平台实例 ID、适配器类型 | `event.platform.id`、`event.platform.type` |
| 消息来源、会话 ID | `event.umo`、`event.umo.session_id` |
| 匹配的指令 | `event.command`，普通消息可能为 `None` |

> [!WARNING]
> 开启隔离对话后，部分平台会按发送者改写群消息的会话 ID。同一群的成员可能有不同的 UMO，请不要从 `session_id` 猜测群号。

<!--@include: ../../_shared/listen-message-event.md#chain-->

遍历 `event.message.chain` 读取消息段。SDK 无法识别的入站消息段会保留为 `UnknownSegment`。

<!--@include: ../../_shared/listen-message-event.md#priority-->

```python
@on.command("hello", priority=1)
async def hello(self, event: MessageEvent):
    return event.plain_result("Hello!")
```

<!--@include: ../../_shared/listen-message-event.md#stop-->

[监听器示例](./listeners.md#messages)中的 `ping` 处理器用 `return event.plain_result("Pong!", propagation=Propagation.STOP)` 在回复后停止传播。只想停止传播时，用 `return event.stop()`。
