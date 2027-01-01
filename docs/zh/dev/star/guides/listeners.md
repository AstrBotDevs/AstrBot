# 监听器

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

你可以把多个过滤器叠在同一个方法上。下面列出常用的装饰器。

| 装饰器 | 用法 |
| --- | --- |
| `@filter.event_message_type(...)` | 使用 `filter.EventMessageType` 中的 `PRIVATE_MESSAGE`、`GROUP_MESSAGE` 或 `OTHER_MESSAGE`。`ALL` 匹配所有消息类型。 |
| `@filter.platform_adapter_type(...)` | 使用 `filter.PlatformAdapterType` 中的适配器类型。用 `\|` 组合多个平台，例如 `TELEGRAM` 和 `DISCORD`。 |
| `@filter.permission_type(...)` | `filter.PermissionType.ADMIN` 只允许 AstrBot 管理员。`MEMBER` 也允许管理员通过。仅限管理员的指令见[权限示例](./commands.md#filters)。 |
| `@filter.regex(...)` | 正则字符串或 `re.compile(...)` 编译的表达式，例如 `r"(?i)^ping$"` 忽略大小写。 |

如果你想观察所有消息，可以用下面的写法。这里只记录消息类型，以免对每条消息都自动回复。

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

::: details 可用的平台类型
当前版本下，`PlatformAdapterType` 支持以下值：`AIOCQHTTP`、`QQOFFICIAL`、`QQOFFICIAL_WEBHOOK`、`TELEGRAM`、`WECOM`、`WECOM_AI_BOT`、`LARK`、`DINGTALK`、`DISCORD`、`SLACK`、`KOOK`、`VOCECHAT`、`WEIXIN_OFFICIAL_ACCOUNT`、`SATORI`、`MISSKEY`、`LINE`、`MATRIX`、`WEIXIN_OC`、`MATTERMOST`、`WEBCHAT`、`ALL`。
:::

<!--@include: ../../_shared/listeners.md#interaction-->
