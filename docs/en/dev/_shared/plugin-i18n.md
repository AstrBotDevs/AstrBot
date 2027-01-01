<!-- #region reply -->
Bot replies follow the session's system language. Plugin management pages and views follow the user's WebUI language. These preferences are independent.

<span id="reply-in-the-session-language"></span>

## Message Reply Language

Set `platform_settings.locale` under **Platforms & Messages → General → System language**. `get_locale` reads the effective configuration, including profile routing, session overrides and the current message snapshot. It returns `zh-CN` or `en-US` and defaults to `zh-CN` for missing or unsupported values. Omit the argument to use the current session, or the default profile outside a message handler. Supply your own translations as the built-in plugins do in their `i18n.py` modules.

Replace `main.py` in the [minimal example](./simple.md) with the following code and send `/greet`.
<!-- #endregion reply -->

<!-- #region translations -->
<span id="translate-webui-labels"></span>

## Directory Structure

```text
your_plugin/
  metadata.yaml
  config.schema.json
  .astrbot-plugin/
    i18n/
      zh-CN.json
      en-US.json
```

Locale file names use WebUI locales, such as `zh-CN.json` and `en-US.json`. Each file must contain a JSON object.

When the current locale has no translation, a field is missing, or the locale file does not exist, AstrBot falls back to the default text:

- Plugin names, card short descriptions, and descriptions fall back to `display_name`, `short_desc`, and `desc` in [`metadata.yaml`](./plugin-metadata.md).
- Configuration text falls back to `description`, `hint`, `labels`, and `subtitles` in [`config.schema.json`](./plugin-config.md).
- View titles fall back to the default title, then the directory name. Supply defaults for other view text in the frontend.

## Metadata

`metadata` overrides the plugin name, card short description, and description shown on plugin pages.

Sidebar plugin group headings, hover cards, and default titles that use the plugin name also read `metadata.display_name` for the current locale and update immediately when the language changes. The sidebar accepts only nonempty strings; missing, blank, or invalid translations fall back to the original `display_name`, then `name`. The existing precedence of `views.<view>.title` over `pages.<view>.title` stays unchanged; grouped views without a valid title still show their directory name. Routes, pinned items, and expanded groups use stable plugin IDs or view paths and do not change with translated names.

```json
{
  "metadata": {
    "display_name": "Greeting Assistant",
    "short_desc": "Greet users by name.",
    "desc": "Greet the sender in the session’s language."
  }
}
```

## Configuration

`config` overrides text from `config.schema.json`. The structure is nested by configuration item name.

Example `config.schema.json`:

```json
{
  "enable": {
    "description": "Enable",
    "type": "bool",
    "hint": "Whether to enable this plugin.",
    "default": true
  },
  "mode": {
    "description": "Mode",
    "type": "string",
    "options": ["fast", "safe"],
    "labels": ["Fast", "Safe"],
    "subtitles": ["Faster responses", "More conservative processing"]
  }
}
```

Corresponding `.astrbot-plugin/i18n/zh-CN.json`:

```json
{
  "config": {
    "enable": {
      "description": "启用",
      "hint": "是否启用这个插件。"
    },
    "mode": {
      "description": "模式",
      "labels": ["快速", "安全"],
      "subtitles": ["更快响应", "更保守的处理"]
    }
  }
}
```

`options` are stored configuration values and should usually not be translated. Use `labels` for select display text. Use `subtitles` for descriptions below each option, aligned with `options` by index.

## Plugin Views

`views` overrides plugin Dashboard View titles, descriptions, and custom text inside plugin views (`pages` is accepted as an alias). The structure is nested by view directory name.

Example plugin view directory:

```text
views/
  settings/
    index.html
```

Corresponding `.astrbot-plugin/i18n/en-US.json`:

```json
{
  "views": {
    "settings": {
      "title": "Settings",
      "description": "Manage advanced settings for this plugin.",
      "save": "Save",
      "reset": "Reset"
    }
  }
}
```

`title` is used by the sidebar, the WebUI shell title, and the view component name on the plugin detail page. `description` is used by the view component description on the plugin detail page. Other fields are read by the page through the bridge:

```js
const bridge = window.AstrBotPluginView;

function render() {
  document.getElementById("save").textContent = bridge.t(
    "views.settings.save",
    "Save",
  );
}

await bridge.ready();
bridge.onContext(render);
```

Use `onContext()` to react to WebUI language changes; with this listener, the Page usually does not need a refresh.

## Nested Configuration

For `object` items in `config.schema.json`, translations use the same nested field structure.

```json
{
  "config": {
    "sub_config": {
      "name": {
        "description": "Name",
        "hint": "The name shown in messages."
      }
    }
  }
}
```

## Template Lists

`template_list` template names and fields can also be translated. Put template names under `templates.<template>.name`, then continue nesting for fields inside the template.

```json
{
  "config": {
    "rules": {
      "description": "Rules",
      "templates": {
        "default": {
          "name": "Default template",
          "threshold": {
            "description": "Threshold",
            "hint": "Triggers the rule after reaching this value."
          }
        }
      }
    }
  }
}
```

## Complete Example

Here is an English translation example for a real configuration:

```json
{
  "metadata": {
    "display_name": "HAPI Vibe Coding Remote",
    "desc": "Connect to a HAPI service and control coding agent sessions from chat platforms."
  },
  "config": {
    "hapi_endpoint": {
      "description": "HAPI service URL",
      "hint": "Example: http://localhost:3006"
    },
    "output_level": {
      "description": "SSE delivery level",
      "hint": "silence: permission requests only; simple: plain text messages and system events; summary: recent N messages when a task completes; detail: all messages in real time",
      "labels": ["Silence", "Simple", "Summary", "Detail"]
    }
  }
}
```

## Constraints

Plugin internationalization only reads the `.astrbot-plugin/i18n` directory. Locale files must use nested JSON objects; dot-key flat entries are not supported.

## Update labels when the language changes

Use the `status` view from the [standalone plugin page](./plugin-views/plugin-page.md). Add the following to `.astrbot-plugin/i18n/zh-CN.json`, merging the fields under `views` if present.

```json
{
  "views": {
    "status": {
      "title": "运行状态",
      "ping": "检查连接"
    }
  }
}
```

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
<!-- #endregion translations -->
