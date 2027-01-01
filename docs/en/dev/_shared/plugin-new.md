<!-- #region welcome -->
Welcome to the AstrBot Plugin Development Guide! We'll walk you through building your first plugin. To follow along, it helps to have a little experience with both of these skills.

1. Programming in Python.
2. Working with Git and GitHub.
<!-- #endregion welcome -->

<!-- #region check -->
Send `/hello` to the bot in your chat app. If your display name is Moon, the bot should reply `Hello, Moon!`.
<!-- #endregion check -->

<!-- #region next -->
## Next steps {#next}

You can follow the [minimal example](./guides/simple.md) to add an argument to `/hello`, or jump straight to a topic that interests you.

- [Plugin metadata](./guides/plugin-metadata.md) covers the full `metadata.yaml` structure, supported platforms and version requirements.
- [Handling events](./guides/listen-message-event.md) helps you choose between [commands](./guides/commands.md), [listeners](./guides/listeners.md) and [event hooks](./guides/hooks.md).
- [Send messages](./guides/send-message.md) covers replies with text, images and other content.
- [Plugin configuration](./guides/plugin-config.md) lets users change the greeting in the WebUI.
- [AI](./guides/ai.md) shows how to call a model, run an agent and register tools.
<!-- #endregion next -->

<!-- #region hello-sdk -->
```python
from astrbot_plugin import MessageEvent, Star, on


class HelloPlugin(Star):
    @on.command("hello")
    async def greet(self, event: MessageEvent):
        yield event.plain_result(f"Hello, {event.message.sender.name}!")
```
<!-- #endregion hello-sdk -->

<!-- #region hello-star -->
```python
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Star


class HelloPlugin(Star):
    @filter.command("hello")
    async def greet(self, event: AstrMessageEvent):
        """Greet the sender."""
        yield event.plain_result(f"Hello, {event.get_sender_name()}!")
```
<!-- #endregion hello-star -->
