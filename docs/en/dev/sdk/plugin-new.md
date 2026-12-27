# Build a plugin with the SDK

When someone sends `/hello`, greet them by name. This plugin needs just a Python file and a manifest.

::: tip Check your environment
The SDK is in technical preview. Use **Python 3.12 or later** and an AstrBot build with the SDK Bridge. See the [test environment guide](https://astrbotdevs.github.io/astrbot-plugin-sdk/testing-guide/). If your existing plugin imports `astrbot.api`, switch to [In-Process](../star/plugin-new.md).
:::

## Create a plugin

Create `data/plugins/astrbot_plugin_hello/` under your AstrBot installation and add these two files.

```text
astrbot_plugin_hello/
├── main.py
└── metadata.yaml
```

### Register a command

In `main.py`, use `@on.command("hello")` to register a command. Its handler receives a `MessageEvent` and yields a text reply.

```python
from astrbot_plugin import MessageEvent, Star, on


class Main(Star):
    @on.command("hello")
    async def hello(self, event: MessageEvent):
        yield event.plain_result(f"Hello, {event.message.sender.name}!")
```

### Declare the entry point {#plugin-metadata}

Set the runtime and entry point in `metadata.yaml`. Replace `author` with your own name.

```yaml
schema_version: 2
name: astrbot_plugin_hello
author: AstrBot
version: 1.0.0
desc: Greet the sender by name
runtime:
  api: sdk
  entrypoint: main:Main
```

AstrBot recognizes an SDK plugin by both `schema_version: 2` and `runtime.api: sdk`. The Runner reads `main:Main` and loads the `Main` class from `main.py`. Update this entry point if you rename either one.

## Check the reply

Reload the plugin in the WebUI or restart AstrBot. Send `/hello` in WebChat. If your nickname is Moon, you should receive `Hello, Moon!`.

If you get no reply, check that the plugin is enabled and inspect the loading logs for the entry point and Runner version. The Runner has its own Python environment. Declare third-party dependencies in the plugin's [`pyproject.toml`](https://astrbotdevs.github.io/astrbot-plugin-sdk/metadata-v2/#选择-sdk-包版本).

## Next steps

- [Minimal example](./guides/simple.md) explains the event, plugin context and permissions.
- [Listen to events](./guides/listen-message-event.md) and [send messages](./guides/send-message.md) to handle arguments and different reply formats.
- [Work with AI](./guides/ai.md) to generate text, register tools and manage conversations.
- Browse the [SDK API reference](https://astrbotdevs.github.io/astrbot-plugin-sdk/ref/) for signatures, parameters and examples generated from source.
