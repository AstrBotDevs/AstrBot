# Send messages

| Goal | Call | Additional permission |
| --- | --- | --- |
| Reply to a command or message | `return event.plain_result("OK")` | None |
| Give immediate feedback while processing | `await event.reply("Working…")` | `message.send` |
| Notify a chat from a background task | `await self.context.messages.send(umo, "Done")` | `message.send` |

## Reply with text and an image

Put `menu.png` next to `main.py` in the [minimal example](./simple.md), replace the contents of `main.py` with the code below and reload the plugin. Send `/menu` to receive a single reply containing text and an image. If the image is missing, the handler sends text and asks the platform to quote the original message. Quote support varies by platform.

```python
from pathlib import Path

from astrbot_plugin import MessageEvent, Star, on
from astrbot_plugin.message_components import Image, Plain


class Main(Star):
    @on.command("menu")
    async def menu(self, event: MessageEvent):
        path = Path(__file__).with_name("menu.png")
        if not path.is_file():
            return event.plain_result("Menu unavailable.", quote=True)
        return event.chain_result([Plain("Menu"), Image.from_file(path)])
```

- For just an image, use `return event.image_result(path)`. The source can be an HTTP(S) URL, a local path, bytes or an `AssetRef`. The SDK automatically uploads local files and bytes.
- To send multiple replies, `yield` each result. The handler resumes when downstream processing finishes for that result.
- To forward an incoming image, reuse its `source` during the same event. Incoming asset references expire when the event ends. [Retain a copy](https://astrbotdevs.github.io/astrbot-plugin-sdk/ref/assets/) before then if you need it later.

## Immediate replies and proactive messages

Merge the following declaration into `metadata.yaml`. This separate `main.py` example tests two delivery paths with `/notifytest`, so expect two different messages.

```yaml
capabilities:
  required:
    - id: message.send
```

```python
from astrbot_plugin import MessageEvent, Star, UMO, on


class Main(Star):
    @on.command("notifytest")
    async def notify_test(self, event: MessageEvent):
        await event.reply("Sending a test notification…", quote=True)
        await self.notify(event.umo)

    async def notify(self, destination: UMO) -> None:
        await self.context.messages.send(
            umo=destination, content="Test notification received."
        )
```

`event.reply()` sends directly through the live platform event, bypassing the reply pipeline. Only use it while the original event is active. Returning or yielding the same content afterwards will send a duplicate.

For a background task, save the destination from `event.umo`. Pass it to the `notify` method above to send a notification even after the event ends. Keep the address as a `UMO` object for `messages.send()`.

See [message components](https://astrbotdevs.github.io/astrbot-plugin-sdk/ref/components/), [message delivery](https://astrbotdevs.github.io/astrbot-plugin-sdk/ref/messages/) and [interactive message components](./plugin-views/chat-message.md).
