# Listeners

<!--@include: ../../_shared/listeners.md#intro-->

```python
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Star


class HelloPlugin(Star):
    @filter.event_message_type(filter.EventMessageType.PRIVATE_MESSAGE)
    @filter.regex(r"^ping$")
    async def ping(self, event: AstrMessageEvent):
        yield event.plain_result("Pong!")
        event.stop_event()
```

<!--@include: ../../_shared/listeners.md#filters-->

You can stack filters on the same method. These are the most common decorators.

| Decorator | Usage |
| --- | --- |
| `@filter.event_message_type(...)` | Use `PRIVATE_MESSAGE`, `GROUP_MESSAGE` or `OTHER_MESSAGE` from `filter.EventMessageType`. `ALL` matches all message types. |
| `@filter.platform_adapter_type(...)` | Select adapters from `filter.PlatformAdapterType`. Combine several with `\|`, for example `TELEGRAM` and `DISCORD`. |
| `@filter.permission_type(...)` | `filter.PermissionType.ADMIN` requires an AstrBot administrator. `MEMBER` also allows administrators. See [administrator commands](./commands.md#filters). |
| `@filter.regex(...)` | A pattern string or compiled `re.compile(...)` expression. Use `r"(?i)^ping$"` to ignore case. |

To observe all messages, use the following handler. It only logs the message type so that the plugin doesn't reply to every message.

```python
@filter.event_message_type(filter.EventMessageType.ALL)
async def observe(self, event: AstrMessageEvent):
    self.logger.debug("Message type: %s", event.get_message_type())
```

<!--@include: ../../_shared/listeners.md#combine-->

```python
@filter.event_message_type(filter.EventMessageType.GROUP_MESSAGE)
@filter.platform_adapter_type(
    filter.PlatformAdapterType.TELEGRAM | filter.PlatformAdapterType.DISCORD
)
@filter.regex(r"^ping$")
async def group_ping(self, event: AstrMessageEvent):
    yield event.plain_result("Pong!")
    event.stop_event()
```

::: details Available platform types
In the current version, `PlatformAdapterType` supports the following values: `AIOCQHTTP`, `QQOFFICIAL`, `QQOFFICIAL_WEBHOOK`, `TELEGRAM`, `WECOM`, `WECOM_AI_BOT`, `LARK`, `DINGTALK`, `DISCORD`, `SLACK`, `KOOK`, `VOCECHAT`, `WEIXIN_OFFICIAL_ACCOUNT`, `SATORI`, `MISSKEY`, `LINE`, `MATRIX`, `WEIXIN_OC`, `MATTERMOST`, `WEBCHAT`, `ALL`.
:::

<!--@include: ../../_shared/listeners.md#interaction-->
