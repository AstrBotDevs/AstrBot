# 监听器

<!--@include: ../../_shared/listeners.md#intro-->

请先在 [`metadata.yaml`](./plugin-metadata.md#capabilities) 中申请 `message.receive`。若已有 `capabilities`，请将这一项合并到 `required` 列表中。

```yaml
capabilities:
  required:
    - id: message.receive
```

接下来，打开 `main.py`，注册监听器。

```python
from astrbot_plugin import MessageEvent, Star, on
from astrbot_plugin.events import MessageType
from astrbot_plugin.results import Propagation


class HelloPlugin(Star):
    @on.message(message_types={MessageType.PRIVATE}, regex=r"^ping$")
    async def ping(self, event: MessageEvent):
        return event.plain_result("Pong!", propagation=Propagation.STOP)
```

<!--@include: ../../_shared/listeners.md#filters-->

`@on.message()` 不传条件时匹配所有送达插件的消息。Core 会先筛选，再把消息发给插件。每个方法使用一个入口装饰器。

| 参数 | 用法 |
| --- | --- |
| `message_types` | 消息类型集合，如 `{MessageType.PRIVATE}`。还可选 `GROUP` 和 `OTHER`。 |
| `platforms` | 适配器 ID 集合，如 `{"telegram", "discord"}`，对应 `event.platform.type`。 |
| `roles` | 发送者角色集合。由 `astrbot_plugin.events` 导入 `SenderRole`，`ADMIN` 匹配管理员，`MEMBER` 只匹配普通成员。 |
| `regex` | 正则字符串或 `re.compile(...)` 编译的表达式。可用 `r"(?i)^ping$"` 忽略大小写。 |
| `priority` | 整数，默认为 `0`，值越大越先执行。 |
| `id`、`description` | 插件内唯一的处理器标识和说明。省略时分别使用方法名和文档字符串。 |

开头的例子用了 `Propagation.STOP`，回复后就停止传播。如果希望其他处理器也能响应，可以直接 `return event.plain_result("Pong!")`。

<!--@include: ../../_shared/listeners.md#combine-->

```python
@on.message(
    message_types={MessageType.GROUP},
    platforms={"telegram", "discord"},
    regex=r"^ping$",
)
async def group_ping(self, event: MessageEvent):
    return event.plain_result("Pong!", propagation=Propagation.STOP)
```

<!--@include: ../../_shared/listeners.md#interaction-->
