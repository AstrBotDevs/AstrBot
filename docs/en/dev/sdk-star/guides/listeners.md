# Listeners

<!--@include: ../../_shared/listeners.md#intro-->

Request `message.receive` in [`metadata.yaml`](./plugin-metadata.md#capabilities). If `capabilities` already exists, add the item to its `required` list.

```yaml
capabilities:
  required:
    - id: message.receive
```

Now open `main.py` and register the listener.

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

Without filters, `@on.message()` matches all messages delivered to the plugin. Core applies the filters before dispatch. Give each handler one entry decorator.

| Parameter | Usage |
| --- | --- |
| `message_types` | A set such as `{MessageType.PRIVATE}`. Other types are `GROUP` and `OTHER`. |
| `platforms` | A set of adapter IDs such as `{"telegram", "discord"}`, matched against `event.platform.type`. |
| `roles` | A set of roles. Import `SenderRole` from `astrbot_plugin.events`. `ADMIN` matches administrators and `MEMBER` matches ordinary members only. |
| `regex` | A pattern string or a compiled `re.compile(...)` expression. Use `r"(?i)^ping$"` to ignore case. |
| `priority` | Integer, default `0`. Higher numbers run first. |
| `id`, `description` | Unique handler ID within the plugin and a description. They default to the method name and docstring respectively. |

The first example uses `Propagation.STOP` to stop processing after the reply. To let other handlers respond too, just `return event.plain_result("Pong!")`.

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
