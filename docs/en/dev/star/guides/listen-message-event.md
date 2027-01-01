# Handling events

<!--@include: ../../_shared/listen-message-event.md#event-->

<span id="message-events"></span>

Both commands and listeners receive an `AstrMessageEvent`. To find out who sent a message and what it contains, start with these methods.

| Information | Access |
| --- | --- |
| Sender ID, name, administrator status | `event.get_sender_id()`, `event.get_sender_name()`, `event.is_admin()` |
| Message ID, time, type | `event.message_obj.message_id`, `event.message_obj.timestamp`, `event.get_message_type()` |
| Processed text, message chain | `event.get_message_str()`, `event.get_messages()` |
| Platform instance ID, adapter type | `event.get_platform_id()`, `event.get_platform_name()` |
| Message origin, session ID | `event.unified_msg_origin`, `event.get_session_id()` |
| Group ID, bot ID | `event.get_group_id()`, `event.get_self_id()`. The group ID is empty in private chats. |

<span id="message-object"></span>

The adapter wraps the message in an `AstrBotMessage` at `event.message_obj`. For platform-specific information, read `event.message_obj.raw_message`.

::: details How the event relates to the message object
![message-event](https://files.astrbot.app/docs/en/dev/star/guides/message-event.svg)

| `AstrBotMessage` attribute | Contents |
| --- | --- |
| `type`, `message_id`, `timestamp` | Message type, ID and timestamp |
| `self_id`, `sender` | Bot ID and sender information, including `user_id` and `nickname` |
| `group`, `group_id` | Group information and ID. In private chats `group` is `None`. |
| `session_id` | Original session ID from the adapter |
| `message`, `message_str` | Message chain and plain text |
| `raw_message` | Original message object. Its type depends on the platform. |
:::

> [!WARNING]
> With **Isolate Conversation** (`platform_settings.unique_session`) enabled, members of the same group can have different session IDs and UMOs. Use `event.get_group_id()` for per-group storage.
>
> QQ, Slack and Matrix use `senderID_groupID`, Lark uses `senderID%groupID`, Misskey uses `sessionID_senderID` and DingTalk keeps only the sender ID. Platforms without an isolation rule, such as Telegram and Discord, keep the original value. Do not infer a group ID from a session ID or UMO.

<!--@include: ../../_shared/listen-message-event.md#chain-->

`event.get_messages()` returns a `list[BaseMessageComponent]`. OneBot v11 also supports the `Poke` segment.

<!--@include: ../../_shared/listen-message-event.md#priority-->

```python
@filter.command("hello", priority=1)
async def hello(self, event: AstrMessageEvent):
    yield event.plain_result("Hello!")
```

<!--@include: ../../_shared/listen-message-event.md#stop-->

The [`ping` listener](./listeners.md#messages) calls `event.stop_event()` after `yield event.plain_result("Pong!")`. To stop without replying, just call `event.stop_event()`.
