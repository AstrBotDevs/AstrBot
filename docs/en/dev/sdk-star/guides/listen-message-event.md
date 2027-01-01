# Handling events

<!--@include: ../../_shared/listen-message-event.md#event-->

<span id="read-the-event"></span>

`MessageEvent` is a snapshot for this invocation. It contains message data while native platform objects stay in Core.

| Information | Access |
| --- | --- |
| Sender ID, name, role | `event.message.sender.id`, `event.message.sender.name`, `event.message.role` |
| Message ID, time, type | `event.message.id`, `event.message.timestamp`, `event.message.type` |
| Processed text, message chain | `event.get_message_str()`, `event.message.chain` |
| Platform instance ID, adapter type | `event.platform.id`, `event.platform.type` |
| Message origin, session ID | `event.umo`, `event.umo.session_id` |
| Command invocation | `event.command`, which can be `None` for ordinary messages |

> [!WARNING]
> With conversation isolation enabled, some adapters rewrite the group session ID per sender. Members of one group can have different UMOs. Do not infer a group ID by parsing `session_id`.

<!--@include: ../../_shared/listen-message-event.md#chain-->

Iterate over `event.message.chain`. Unrecognized inbound segments appear as `UnknownSegment`.

<!--@include: ../../_shared/listen-message-event.md#priority-->

```python
@on.command("hello", priority=1)
async def hello(self, event: MessageEvent):
    return event.plain_result("Hello!")
```

<!--@include: ../../_shared/listen-message-event.md#stop-->

The [`ping` listener](./listeners.md#messages) uses `return event.plain_result("Pong!", propagation=Propagation.STOP)` to stop propagation after replying. To stop without a reply, use `return event.stop()`.
