# Plugin configuration

Put `config.schema.json` in your local plugin's root directory. AstrBot uses it to generate a WebUI form. Read the values saved by the user through `self.config`. Reading your own configuration needs no extra permissions.

## Edit a greeting in the WebUI

Create `config.schema.json` next to `metadata.yaml` in the [minimal example](./simple.md). Here `type` selects a single-line text field, `description` labels the field and `default` supplies the initial value.

```json
{
  "greeting": {
    "type": "string",
    "description": "Greeting",
    "default": "Hello!"
  }
}
```

Replace `main.py` with the code below. The type parameter on `Star` describes the configuration the plugin receives. This example uses string fields and allows `None` if no values arrive.

```python
from astrbot_plugin import MessageEvent, Star, lifecycle, on


class Main(Star[dict[str, str] | None]):
    @on.command("greet")
    async def greet(self, event: MessageEvent):
        greeting = (self.config or {}).get("greeting", "Hello!")
        return event.plain_result(greeting)

    @lifecycle.config_changed
    async def refresh(
        self, event: lifecycle.ConfigChangedEvent[dict[str, str] | None]
    ) -> None:
        if event.previous != event.current:
            self.logger.info("Greeting configuration updated")
```

Reload the plugin and send `/greet` to see the starting value. Open the plugin configuration from **Plugins** in the WebUI, edit the greeting and save. Send `/greet` again to verify the new reply.

![Greeting field in the WebUI](../../star/guides/images/plugin-config-minimal.png)

Both plugin types use the same WebUI controls. See the [In-Process guide's control examples](../../star/guides/plugin-config.md#string) for more `config.schema.json` examples, including dropdowns, switches and model selectors. Use the code on this page to read the values in an SDK plugin.

## When settings change

- AstrBot reads `config.schema.json` first and falls back to `_conf_schema.json` only when the first file is absent.
- `self.config` and `self.context.config` refer to the same values. When the Runner receives an update, it replaces the configuration before calling `@lifecycle.config_changed`. Compare `event.previous` and `event.current` to detect changes. Omit this callback if handlers only need to read the latest settings.
- For local plugins, the host saves settings in `data/config/<plugin directory name>_config.json`. Editing the dictionary in memory won't persist changes on the host. Save settings in the WebUI and use [plugin storage](./storage.md) for runtime state.

[Lifecycle API reference](https://astrbotdevs.github.io/astrbot-plugin-sdk/ref/lifecycle/)
