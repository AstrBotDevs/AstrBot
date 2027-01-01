# Minimal example

<!--@include: ../../_shared/simple.md#intro-->

```python
from astrbot_plugin import MessageEvent, Star, on


class HelloPlugin(Star):
    @on.command("hello")
    async def hello(self, event: MessageEvent, name: str = "") -> str:
        return f"Hello, {name or event.message.sender.name}!"
```

Run `astr dev plugin run` again, or reload a locally installed plugin in the WebUI. Returning a string replies to the current message without extra permissions.

<!--@include: ../../_shared/simple.md#verify-->

1. **Load the plugin.** The Runner reads `runtime.entrypoint: main:HelloPlugin` and creates a `HelloPlugin` instance. The `Star` base class provides `self.context`, `self.config` and `self.logger`.
2. **Match the command.** `@on.command("hello")` registers the command name. AstrBot passes the supplied argument as `name`. If omitted, the default applies.
3. **Send a reply.** The handler receives a snapshot of the message through `event`. AstrBot sends the returned string as a reply. See [Send messages](./send-message.md) for replies with text and images.

## Access services {#services}

Use `self.context` to access AstrBot services. Later examples use `ctx` as shorthand for `self.context`. For example, after `ctx = self.context`, use `await ctx.get_locale(event.umo)` to read the current session's language.

| Task | Where to start |
| --- | --- |
| Inspect your plugin, configuration and granted capabilities | `ctx.plugin`, [`ctx.config`](./plugin-config.md), [`ctx.capabilities`](./plugin-metadata.md#capabilities) |
| Send messages, keep attachments and wait for replies | [`ctx.messages`](./send-message.md), [`ctx.assets`](./send-message.md#assets), [`ctx.sessions`](./session-control.md) |
| Use models, run agents and register tools | [`ctx.models`](./ai/models.md), [`ctx.agent`](./ai/agent.md), [`ctx.tools`](./ai/tools.md) |
| Manage conversations and read personas | [`ctx.conversations`](./ai/conversations.md), [`ctx.personas`](./ai/other.md) |
| Store data and render images | [`ctx.storage`](./storage.md), [`ctx.t2i`](./html-to-pic.md) |
| Inspect plugins, call other plugins and register web routes | [`ctx.plugins`](./other.md), [`ctx.service`](./plugin-services.md), [`ctx.web`](./plugin-views/web-api.md) |

For instance, [waiting for a reply](./session-control.md) requires `message.wait`. Add this block at the top level of `metadata.yaml`, alongside `runtime`. If you already have a `capabilities` block, merge the lists.

```yaml
capabilities:
  required:
    - id: message.wait
```

Missing required permissions prevent the plugin from loading. For an optional feature, declare its permission under `optional` and check `self.context.capabilities.has("message.wait")` before using it. For the declaration format, see [Plugin metadata](./plugin-metadata.md#capabilities). The [capability table](./plugin-metadata.md#capability-list) lists the available permissions.
