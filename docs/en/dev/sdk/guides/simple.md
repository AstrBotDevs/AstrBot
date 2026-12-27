# Minimal example

Extend the [first plugin](../plugin-new.md#plugin-metadata) so that `/hello` accepts an optional name. Keep `metadata.yaml` and replace `main.py` with the following code.

```python
from astrbot_plugin import MessageEvent, Star, on


class Main(Star):
    @on.command("hello")
    async def hello(self, event: MessageEvent, name: str = "") -> str:
        return f"Hello, {name or event.message.sender.name}!"
```

Reload the plugin. Send `/hello Moon`, then `/hello`. The first reply is `Hello, Moon!` and the second uses your nickname. Returning a string replies to the current message without extra permissions.

## How the command runs

1. **Load the plugin.** The Runner reads `runtime.entrypoint: main:Main` and creates a `Main` instance. The `Star` base class provides `self.context`, `self.config` and `self.logger`.
2. **Match the command.** `@on.command("hello")` registers the command name. AstrBot passes the supplied argument as `name`. If omitted, the default applies.
3. **Send a reply.** The handler receives a snapshot of the message through `event`. AstrBot sends the returned string as a reply. See [Send messages](./send-message.md) for replies with text and images.

## Access services

Use [`self.context`](https://astrbotdevs.github.io/astrbot-plugin-sdk/ref/context/) to access services provided by the Host. The guides use `ctx` as shorthand for `self.context`.

For instance, [waiting for a reply](./session-control.md) requires `message.wait`. Add this block at the top level of `metadata.yaml`, alongside `runtime`. If you already have a `capabilities` block, merge the lists.

```yaml
capabilities:
  required:
    - id: message.wait
```

Missing required permissions prevent the plugin from loading. For an optional feature, declare its permission under `optional` and check `self.context.capabilities.has("message.wait")` before using it. See [Capabilities and services](https://astrbotdevs.github.io/astrbot-plugin-sdk/capabilities-v1/) for the full list.
