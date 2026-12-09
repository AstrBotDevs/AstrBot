# Plugin Configuration

Define `_conf_schema.json` in your plugin directory. AstrBot uses it to generate a WebUI form and passes the configuration to your plugin.

## Minimal example

Add `_conf_schema.json` to your [plugin template](./simple.md):

```json
{
  "greeting": {
    "type": "string",
    "description": "Greeting",
    "default": "Hello!"
  }
}
```

Receive and read the configuration in `main.py`:

```python
from astrbot.api import AstrBotConfig
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star


class GreetingPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config

    @filter.command("greet")
    async def greet(self, event: AstrMessageEvent):
        yield event.plain_result(self.config["greeting"])
```

Reload the plugin and open its configuration from the WebUI **Plugins** page. Change the greeting, click **Save and Close**, and send `/greet` to receive the configured reply.

![Minimal configuration form in the WebUI](./images/plugin-config-minimal.png)

## Control examples

Each JSON example below is a complete `_conf_schema.json`. Use one on its own or combine the fields you need into a single file.

### Single-line text {#string}

Use `string` for a single line of text.

```json
{
  "nickname": {
    "type": "string",
    "description": "Assistant name",
    "default": "AstrBot"
  }
}
```

![Single-line text](./images/plugin-config-string.png)

### Multiline text {#text}

Use `text` for a multiline input.

```json
{
  "reply_template": {
    "type": "text",
    "description": "Reply template",
    "default": "Hello!\nHow can I help?"
  }
}
```

![Multiline text](./images/plugin-config-text.png)

### Number inputs {#number}

Use `int` for integers and `float` for fractional values.

```json
{
  "retries": {
    "type": "int",
    "description": "Retry count",
    "default": 3
  },
  "timeout": {
    "type": "float",
    "description": "Timeout (seconds)",
    "default": 2.5
  }
}
```

![Number inputs](./images/plugin-config-number.png)

### Switch {#bool}

A `bool` stores `true` or `false`.

```json
{
  "enabled": {
    "type": "bool",
    "description": "Enable automatic replies",
    "default": true
  }
}
```

![Switch](./images/plugin-config-bool.png)

### Password input {#secret}

Add `secret: true` to mask a `string`; string lists also support it. Masking does not encrypt the saved value. The example key is fictional.

```json
{
  "api_key": {
    "type": "string",
    "description": "API Key",
    "default": "demo-key-not-a-real-secret",
    "secret": true
  }
}
```

![Password input](./images/plugin-config-secret.png)

### Single-select dropdown {#select}

`options` contains saved values, `labels` supplies display names, and `subtitles` supplies descriptions, matched by position. The screenshot shows the open dropdown.

```json
{
  "reply_mode": {
    "type": "string",
    "description": "Reply style",
    "default": "short",
    "options": [
      "short",
      "detailed"
    ],
    "labels": [
      "Brief",
      "Detailed"
    ],
    "subtitles": [
      "For quick questions",
      "Include steps and explanations"
    ]
  }
}
```

![Single-select dropdown](./images/plugin-config-select.png)

### Multi-select dropdown {#multiselect}

Use `list` with `options` for a multi-select dropdown that saves a list of option values.

```json
{
  "channels": {
    "type": "list",
    "description": "Enabled in",
    "default": [
      "private"
    ],
    "options": [
      "private",
      "group"
    ],
    "labels": [
      "Private chats",
      "Group chats"
    ]
  }
}
```

![Multi-select dropdown](./images/plugin-config-multiselect.png)

### Checkbox group {#checkbox}

Add `render_type: "checkbox"` to a multi-select field to display checkboxes.

```json
{
  "channels": {
    "type": "list",
    "description": "Enabled in",
    "default": [
      "private"
    ],
    "render_type": "checkbox",
    "options": [
      "private",
      "group"
    ],
    "labels": [
      "Private chats",
      "Group chats"
    ]
  }
}
```

![Checkbox group](./images/plugin-config-checkbox.png)

### Slider {#slider}

For `int` and `float`, `slider` defines the minimum, maximum, and step.

```json
{
  "temperature": {
    "type": "float",
    "description": "Randomness",
    "default": 0.7,
    "slider": {
      "min": 0,
      "max": 2,
      "step": 0.1
    }
  }
}
```

![Slider](./images/plugin-config-slider.png)

### String list {#list}

Without `options`, a `list` opens an editor for adding or removing strings. The screenshot shows the editor after clicking Add More.

```json
{
  "keywords": {
    "type": "list",
    "description": "Trigger words",
    "default": [
      "AstrBot",
      "help"
    ]
  }
}
```

![String list](./images/plugin-config-list.png)

### Code editor {#editor}

`editor_mode` replaces the text input with a code editor. Set `editor_language` for syntax highlighting and `editor_theme` to `vs-light` or `vs-dark`. The saved value remains a string.

```json
{
  "payload": {
    "type": "text",
    "description": "Request body",
    "default": "{\n  \"temperature\": 0.7\n}",
    "editor_mode": true,
    "editor_language": "json",
    "editor_theme": "vs-light"
  }
}
```

![Code editor](./images/plugin-config-editor.png)

### File upload {#file}

A `file` field stores a list of uploaded file paths (max `500 MiB` per file; same filename overwrites in place), and `file_types` lists allowed extensions. At runtime, `self.config["reference_files"]` holds **`list[str]` of POSIX paths relative to `StarTools.get_data_dir()`** (e.g. `["files/reference_files/doc.pdf"]`). Always join against `StarTools.get_data_dir()` before opening:

```python
from astrbot.api.star import StarTools

data_dir = StarTools.get_data_dir()  # data/plugin_data/<metadata.name>
for rel_path in self.config["reference_files"]:
    full_path = data_dir / rel_path
```

The screenshot shows the upload dialog.

```json
{
  "reference_files": {
    "type": "file",
    "description": "Reference files",
    "default": [],
    "file_types": [
      "pdf",
      "txt"
    ]
  }
}
```

![File upload](./images/plugin-config-file.png)

### Configuration group {#object}

Define child fields in `object.items` (**`"items"` is required**—omitting it raises `KeyError` on load). `collapsed: true` starts a group collapsed; click its title to expand it, as shown. The outermost configuration object cannot collapse.

```json
{
  "advanced": {
    "type": "object",
    "description": "Advanced settings",
    "collapsed": true,
    "items": {
      "timeout": {
        "type": "int",
        "description": "Timeout (seconds)",
        "default": 30
      },
      "retries": {
        "type": "int",
        "description": "Retry count",
        "default": 3
      }
    }
  }
}
```

![Configuration group](./images/plugin-config-object.png)

### Key-value editor {#dict}

Use `dict` for editable key-value pairs. Optional `template_schema` provides types and defaults for common keys (supports `string`, `int`/`float`/`number`, `bool`/`boolean`, and `options` select; clearing a field removes its key from the saved dict; user-added custom keys may store strings, numbers, booleans, or parsed JSON `dict`/`list` values). The screenshot shows the open editor.

```json
{
  "headers": {
    "type": "dict",
    "description": "Custom headers",
    "default": {
      "X-App": "demo"
    },
    "template_schema": {
      "X-App": {
        "type": "string",
        "description": "Application ID",
        "default": "demo"
      }
    }
  }
}
```

![Key-value editor](./images/plugin-config-dict.png)

### Template list {#template-list}

`templates` defines repeatable structures, and `display_item` selects a summary field (only works when the target field has `type: "string"`, including dot-paths into a 1-level nested `object`). At most one level of nested `object` is rendered inside a template, and newly added fields are not automatically backfilled into existing saved entries on load (use `entry.get(...)`). The screenshot shows an added, expanded entry. Saved entries include a `__template_key` identifier.

```json
{
  "rules": {
    "type": "template_list",
    "description": "Reply rules",
    "default": [],
    "templates": {
      "keyword": {
        "name": "Keyword reply",
        "display_item": "keyword",
        "items": {
          "keyword": {
            "type": "string",
            "description": "Keyword",
            "default": "help"
          },
          "reply": {
            "type": "text",
            "description": "Reply text",
            "default": "Please describe your problem."
          }
        }
      }
    }
  }
}
```

![Template list](./images/plugin-config-template-list.png)

Example of the saved `rules` value:

```json
{
  "rules": [
    {
      "__template_key": "keyword",
      "keyword": "help",
      "reply": "Please describe your problem."
    }
  ]
}
```

### Model selectors {#provider}

Each single-select field lists configured providers of one type and saves the selected provider instance ID (for multi-select chat models, use `select_providers` with `type: "list"`). In addition to the chat and speech selectors shown below, `_special` accepts:

- `select_provider_embedding`: embedding models
- `select_provider_rerank`: reranking models
- `select_provider_decision`: decision models

```json
{
  "chat_model": {
    "type": "string",
    "description": "Chat model",
    "default": "",
    "_special": "select_provider"
  },
  "chat_models": {
    "type": "list",
    "description": "Multiple chat models",
    "default": [],
    "_special": "select_providers"
  },
  "stt_model": {
    "type": "string",
    "description": "Speech recognition model",
    "default": "",
    "_special": "select_provider_stt"
  },
  "tts_model": {
    "type": "string",
    "description": "Speech synthesis model",
    "default": "",
    "_special": "select_provider_tts"
  }
}
```

The screenshot shows the chat-model menu with demo entries.

![Model selectors](./images/plugin-config-provider.png)

### Persona selector {#persona}

Choose an existing persona and save its ID. The screenshot uses demo personas.

```json
{
  "persona": {
    "type": "string",
    "description": "Persona",
    "default": "",
    "_special": "select_persona"
  }
}
```

![Persona selector](./images/plugin-config-persona.png)

### Knowledge-base selector {#knowledge}

Knowledge bases support multiple selections; use `type: "list"`. The saved value is a **`list[str]` of knowledge base names (`kb_name`, not `kb_id`)**—pass it directly to `context.kb_manager.retrieve(..., kb_names=self.config["knowledge_bases"])` or `get_kb_by_name()`. The screenshot uses demo knowledge bases.

```json
{
  "knowledge_bases": {
    "type": "list",
    "description": "Knowledge bases",
    "default": [],
    "_special": "select_knowledgebase"
  }
}
```

![Knowledge-base selector](./images/plugin-config-knowledge.png)

### User selector {#sender}

Search recorded users by name or ID and save a list of user IDs. An unlisted ID can be added manually. The screenshot uses demo users.

```json
{
  "users": {
    "type": "list",
    "description": "Selected users",
    "default": [],
    "_special": "sender_id"
  }
}
```

![User selector](./images/plugin-config-sender.png)

### Session selector {#umo}

Save a list of complete UMOs. For a single selection, use `type: "string"` and `default: ""` to save one UMO. Unlisted UMOs can be entered manually. The screenshot uses demo sessions.

```json
{
  "sessions": {
    "type": "list",
    "description": "Target sessions",
    "default": [],
    "_special": "umo"
  }
}
```

![Session selector](./images/plugin-config-umo.png)

## Common fields

Every field requires a `type` (`int`, `float`, `bool`, `string`, `text`, `list`, `object`, `dict`, `template_list`, or `file`). Add these optional properties as needed:

| Property | Min version | Purpose |
| --- | --- | --- |
| `description` | `v3.4.15` | Label displayed in the form |
| `default` | `v3.4.15` | Value used when the field is not configured; must match `type` |
| `hint` | `v3.4.15` | Additional guidance for the field |
| `obvious_hint` | `v3.4.15` | Set to `true` to highlight `hint` with a `‼️` prefix |
| `invisible` | `v3.4.15` | Set to `true` to hide the field in the WebUI |
| `condition` | `v4.0.0` | Conditional visibility map, e.g. `{"enabled": true}` — shown only when all referenced sibling keys strictly match (inside nested `object` or `template_list`, only keys in the current scope are visible, not outer/root keys) |
| `collapsed` | `v4.30.0` | For `object` groups; set to `true` to collapse the group by default |

> [!TIP]
> Minimum AstrBot versions for newer controls: `editor_mode` (`>= v3.5.10`), `_special` / `condition` (`>= v4.0.0`), `slider` (`>= v4.9.2`), `template_list` (`>= v4.10.4`), `file` (`>= v4.13.0`), `dict` (`>= v4.26.8`, user-added key preservation since `v4.28.0`), `secret` (`>= v4.28.0`), `subtitles` (`>= v4.29.1`), and `collapsed` (`>= v4.30.0`). Set `astrbot_version` in `metadata.yaml` accordingly.

`description`, `hint`, and option `labels` and `subtitles` support [plugin localization](./plugin-i18n.md).

## Saving and updating

Read and modify `AstrBotConfig` like a dictionary. To persist changes from your plugin, call `save_config()` (or the non-blocking `await save_config_async()` in async handlers, `>= v4.26.7`):

```python
self.config["greeting"] = "Welcome back!"
self.config.save_config()
# Or in async handlers:
# await self.config.save_config_async()
```

Configuration is stored in `data/config/<plugin_directory_name>_config.json`. After updating `_conf_schema.json`, reload the plugin. AstrBot fills in defaults for new fields and removes fields that are no longer in the schema.

> [!WARNING]
> **`AstrBotConfig` Runtime Caveats**:
> - If a plugin has **no** `_conf_schema.json`, AstrBot instantiates `Star` without a `config` argument; declare `def __init__(self, context: Context, config: AstrBotConfig | None = None)`.
> - `save_config(replace_config=...)` and `save_config_async(replace_config=...)` merge via `dict.update()` rather than replacing the whole dict; storing `None` causes the next load's integrity check to reset that key to its schema default.
> - Saving from the WebUI automatically hot-reloads the plugin, whereas calling `save_config()` in Python does not reload it.
