# Handle message events

Use `@on.command` when the user invokes a command. To match ordinary messages, use `@on.message` and declare `message.receive`. Put only one entry point decorator on each handler.

## Commands with arguments

Each example on this page can replace `main.py` in the [minimal example](./simple.md). Keep the `main:Main` entry point in `metadata.yaml`.

```python
from astrbot_plugin import MessageEvent, Star, on


class Main(Star):
    @on.command("math add", aliases=("math plus",))
    async def add(self, event: MessageEvent, left: int, right: int = 2):
        return event.plain_result(str(left + right))
```

Send `/math add 3` to get `5` or `/math plus 3 4` to get `7`. Spaces separate the levels of a command path. An alias must include the same parent path, here `math`.

AstrBot converts arguments based on their type annotations. It supports `str`, `int`, `float` and `bool`. If conversion fails, the handler does not run. When you need the event, place `event: MessageEvent` immediately after `self`. Even when the user invokes an alias, `event.command.path` holds the registered path and `event.command.arguments` includes converted values and defaults.

## Listen for ordinary messages

Merge this permission into `metadata.yaml` and reload the plugin. The handler responds to `ping` in a private chat without a command prefix.

```yaml
capabilities:
  required:
    - id: message.receive
```

```python
from astrbot_plugin import MessageEvent, Star, on
from astrbot_plugin.events import MessageType
from astrbot_plugin.results import Propagation


class Main(Star):
    @on.message(message_types={MessageType.PRIVATE}, regex=r"^ping$")
    async def ping(self, event: MessageEvent):
        return event.plain_result("Pong!", propagation=Propagation.STOP)
```

AstrBot applies filters before passing the message to the plugin. All conditions must match. Within each collection, any one value can match. Omit a filter to leave that field unrestricted.

| Filter | What it matches |
| --- | --- |
| `message_types` | The message type, such as `MessageType.GROUP` for group chats |
| `platforms` | The adapter type in `event.platform.type`, which can differ from the platform instance ID |
| `roles` | The sender's role. `astrbot_plugin.events.SenderRole.MEMBER` excludes administrators |
| `regex` | A pattern applied to the trimmed message text, available only on `@on.message` |

Handlers with higher `priority` run first. Replies allow the event to continue by default. The example sets `Propagation.STOP` to stop propagation after replying. To stop without replying, use `return event.stop()`.

## Read the event

- `event.message.sender.id` and `event.message.sender.name` give you the sender's ID and display name.
- `event.get_message_str()` returns the text processed by AstrBot. Iterate over `event.message.chain` to read images, mentions and other segments in order.
- `event.umo` identifies the chat for [proactive messages](./send-message.md) and [follow-up replies](./session-control.md).

Use [hooks](https://astrbotdevs.github.io/astrbot-plugin-sdk/ref/hooks/) to observe model requests and tool calls. See the [event registration reference](https://astrbotdevs.github.io/astrbot-plugin-sdk/ref/on/) for all decorator arguments.
