# Plugin internationalization

Bot replies follow the session's system language. Plugin management pages and views follow the user's WebUI language. These preferences are independent.

## Reply in the session language

Replace `main.py` in the [minimal example](./simple.md) with this code and send `/greet`. The host grants `session.locale` by default.

```python
from astrbot_plugin import MessageEvent, Star, on


class Main(Star):
    @on.command("greet")
    async def greet(self, event: MessageEvent):
        locale = await self.context.get_locale(event.umo)
        greeting = "Hello!" if locale == "en-US" else "你好！"
        return event.plain_result(greeting)
```

`get_locale` accepts an SDK `UMO` object. Omitting the argument uses the current message's session, or the default profile when no message is active. The host returns `zh-CN` or `en-US` from the effective `platform_settings.locale`. Missing or unsupported values fall back to `zh-CN`. The plugin supplies its own translations.

## Translate WebUI labels

Create `.astrbot-plugin/i18n/zh-CN.json` inside the plugin directory. Add a file for each additional language, such as `en-US.json`. Each file contains a JSON object.

```json
{
  "metadata": {
    "display_name": "问候助手",
    "desc": "根据当前会话的语言发送问候。"
  },
  "config": {
    "enabled": {
      "description": "启用问候"
    }
  },
  "views": {
    "status": {
      "title": "运行状态",
      "ping": "检查连接"
    }
  }
}
```

- `metadata` translates the plugin name and description. Missing fields fall back to the defaults in `metadata.yaml`.
- `config` mirrors the field structure in [`config.schema.json`](./plugin-config.md). For a dropdown, translate `labels` and keep the stored `options` values unchanged.
- Each `views` key names a view directory. WebUI uses `title` and `description`. View scripts can read other keys directly.

## Update labels when the language changes

Add `en-US.json` in the same directory with the corresponding English button label.

```json
{
  "views": {
    "status": {
      "title": "Status",
      "ping": "Ping"
    }
  }
}
```

Append this code to `app.js` from the [standalone page](./plugin-views/plugin-page.md) example. It reuses the initialized `bridge`.

```js
bridge.onContext(() => {
  document.querySelector("#ping").textContent = bridge.t("views.status.ping", "Ping")
})
```

Reload the plugin and reopen the view. Switch the WebUI language to see the button alternate between **检查连接** and **Ping**. `bridge.t` looks up the current language, then `zh-CN` and `en-US`, before using the supplied fallback.
