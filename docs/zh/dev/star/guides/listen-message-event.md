# 事件处理

<!--@include: ../../_shared/listen-message-event.md#event-->

<span id="消息事件"></span>

指令和监听器收到的 `event` 都是 `AstrMessageEvent`。如果你只想知道是谁发了什么，可以先看看下面几个常用方法。

| 信息 | 读取方式 |
| --- | --- |
| 发送者 ID、昵称、是否为管理员 | `event.get_sender_id()`、`event.get_sender_name()`、`event.is_admin()` |
| 消息 ID、时间、类型 | `event.message_obj.message_id`、`event.message_obj.timestamp`、`event.get_message_type()` |
| 处理过的文本、消息链 | `event.get_message_str()`、`event.get_messages()` |
| 平台实例 ID、适配器类型 | `event.get_platform_id()`、`event.get_platform_name()` |
| 消息来源、会话 ID | `event.unified_msg_origin`、`event.get_session_id()` |
| 群号、机器人 ID | `event.get_group_id()`、`event.get_self_id()`。私聊的群号为空字符串。 |

<span id="消息对象"></span>

`event.message_obj` 是适配器封装的 `AstrBotMessage`。需要读取平台特有的数据时，可以访问 `event.message_obj.raw_message`。

::: details 查看消息事件和消息对象的关系
![message-event](https://files.astrbot.app/docs/zh/dev/star/guides/message-event.svg)

| `AstrBotMessage` 属性 | 含义 |
| --- | --- |
| `type`、`message_id`、`timestamp` | 消息类型、消息 ID 和时间戳 |
| `self_id`、`sender` | 机器人 ID 和发送者信息，后者包含 `user_id` 和 `nickname` |
| `group`、`group_id` | 群信息和群号。私聊时 `group` 为 `None` |
| `session_id` | 适配器提供的原始会话 ID |
| `message`、`message_str` | 消息链和纯文本内容 |
| `raw_message` | 适配器收到的原始消息对象，具体类型取决于平台 |
:::

> [!WARNING]
> 开启**隔离对话**（`platform_settings.unique_session`）后，同一群的成员可能有不同的会话 ID 和 UMO。按群存储数据时，请用 `event.get_group_id()` 获取群号。
>
> 例如 QQ、Slack 和 Matrix 的会话 ID 会变为 `发送者ID_群ID`，飞书使用 `发送者ID%群ID`，Misskey 使用 `会话ID_发送者ID`，钉钉只保留发送者 ID。Telegram 和 Discord 等未实现隔离的平台保持原值。请勿从会话 ID 或 UMO 推断群号。

<!--@include: ../../_shared/listen-message-event.md#chain-->

`event.get_messages()` 返回 `list[BaseMessageComponent]`。OneBot v11 还支持戳一戳消息段 `Poke`。

<!--@include: ../../_shared/listen-message-event.md#priority-->

```python
@filter.command("hello", priority=1)
async def hello(self, event: AstrMessageEvent):
    yield event.plain_result("Hello!")
```

<!--@include: ../../_shared/listen-message-event.md#stop-->

[监听器示例](./listeners.md#messages)中的 `ping` 处理器先 `yield event.plain_result("Pong!")`，再调用 `event.stop_event()`。如果无需回复，直接调用 `event.stop_event()`。
