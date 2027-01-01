# Minimal example

<!--@include: ../../_shared/simple.md#intro-->

```python
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Star


class HelloPlugin(Star):
    @filter.command("hello")
    async def hello(self, event: AstrMessageEvent, name: str = ""):
        """Greet the supplied name or the sender."""
        yield event.plain_result(f"Hello, {name or event.get_sender_name()}!")
```

Reload the plugin on the **Plugins** page in the WebUI.

<!--@include: ../../_shared/simple.md#verify-->

1. **Load the plugin.** AstrBot loads `HelloPlugin`, a `Star` subclass in `main.py`. If you define `__init__`, accept `context: Context` and call `super().__init__(context)`.
2. **Match the command.** `@filter.command("hello")` registers the command. The first two handler parameters are `self` and `event`. The next parameter, `name`, receives the argument or its default. The handler docstring becomes the command description.
3. **Send a reply.** The `AstrMessageEvent` object exposes the text as `event.message_str` and the message object as `event.message_obj`. Use `yield` to pass the result to AstrBot for [delivery](./send-message.md).

## Access services {#services}

`Star` provides `self.context` and `self.logger`. Later examples use `ctx` for `self.context`. Use it to [call a model](./ai/models.md) or [access plugin services](./plugin-services.md). When a snippet omits the class definition, place the handler inside the plugin class.

Use `self.logger.info("Handling /hello")` to log activity. If the plugin keeps connections open or starts background tasks, define `async def terminate(self)` inside the class to release resources when the plugin is disabled or unloaded.
