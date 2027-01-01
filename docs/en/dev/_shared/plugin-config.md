<!-- #region intro -->
Define `config.schema.json` in your plugin directory. AstrBot uses it to generate a WebUI form and passes the configuration to your plugin.

AstrBot still supports `_conf_schema.json`. If both files exist, AstrBot reads only `config.schema.json`. Renaming the schema leaves the location of saved settings unchanged. Keep the old filename if your plugin needs to support older AstrBot versions.
<!-- #endregion intro -->

<!-- #region schema -->
<span id="edit-a-greeting-in-the-webui"></span>

## Minimal example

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
<!-- #endregion schema -->

<!-- #region controls -->
Reload the plugin and send `/greet` to see the starting value. Open the plugin configuration from **Plugins** in the WebUI, edit the greeting and save. Send `/greet` again to verify the new reply.

![Greeting field in the WebUI](../../star/guides/images/plugin-config-minimal.png)

## Control examples

Each JSON example below is a complete `config.schema.json`. Use one on its own or combine the fields you need into a single file.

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

![Single-line text](../../star/guides/images/plugin-config-string.png)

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

![Multiline text](../../star/guides/images/plugin-config-text.png)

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

![Number inputs](../../star/guides/images/plugin-config-number.png)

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

![Switch](../../star/guides/images/plugin-config-bool.png)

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

![Password input](../../star/guides/images/plugin-config-secret.png)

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

![Single-select dropdown](../../star/guides/images/plugin-config-select.png)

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

![Multi-select dropdown](../../star/guides/images/plugin-config-multiselect.png)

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

![Checkbox group](../../star/guides/images/plugin-config-checkbox.png)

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

![Slider](../../star/guides/images/plugin-config-slider.png)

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

![String list](../../star/guides/images/plugin-config-list.png)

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

![Code editor](../../star/guides/images/plugin-config-editor.png)

### File upload {#file}

A `file` field stores a list of uploaded file paths. `file_types` lists allowed extensions. The screenshot shows the upload dialog.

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

![File upload](../../star/guides/images/plugin-config-file.png)

### Configuration group {#object}

Define child fields in `object.items`. `collapsed: true` starts a group collapsed; click its title to expand it, as shown. The outermost configuration object cannot collapse.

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

![Configuration group](../../star/guides/images/plugin-config-object.png)

### Key-value editor {#dict}

Use `dict` for editable key-value pairs. Optional `template_schema` provides types and defaults for common keys. The screenshot shows the open editor.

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

![Key-value editor](../../star/guides/images/plugin-config-dict.png)

### Template list {#template-list}

`templates` defines repeatable structures, and `display_item` selects a summary field. The screenshot shows an added, expanded entry. Saved entries include a `__template_key` identifier.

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

![Template list](../../star/guides/images/plugin-config-template-list.png)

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

Each single-select field lists configured providers of one type and saves the selected provider instance ID. In addition to the chat and speech selectors shown below, `_special` accepts:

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

![Model selectors](../../star/guides/images/plugin-config-provider.png)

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

![Persona selector](../../star/guides/images/plugin-config-persona.png)

### Knowledge-base selector {#knowledge}

Knowledge bases support multiple selections; use `type: "list"`. The screenshot uses demo knowledge bases.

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

![Knowledge-base selector](../../star/guides/images/plugin-config-knowledge.png)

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

![User selector](../../star/guides/images/plugin-config-sender.png)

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

![Session selector](../../star/guides/images/plugin-config-umo.png)

### Additional built-in selectors {#more-selectors}

Beyond the selectors illustrated above, the WebUI config renderer also supports the following `_special` control values:

| `_special` value | Recommended `type` | Purpose |
| --- | --- | --- |
| `select_providers` | `list` | Multi-select chat model providers |
| `select_agent_configs` | `list` | Multi-select subagent configurations |
| `select_plugin_set` | `list` | Select a plugin set (supports `"selection_only": true`) |

## Common fields

Every field requires a `type`. Add these optional properties as needed:

| Property | Purpose |
| --- | --- |
| `description` | Label displayed in the form |
| `default` | Value used when the field is not configured; must match `type` |
| `hint` | Additional guidance for the field |
| `obvious_hint` | Set to `true` to display `hint` directly |
| `invisible` | Set to `true` to hide the field in the WebUI |
| `condition` | Conditional visibility map (e.g. `{"enable": true}`); shows the field or section only when matched |
| `readonly` | Set to `true` to render as read-only/disabled (supported by `options` select/autocomplete controls and `umo` / `sender_id` selectors) |
| `show_key` | Set to `true` to display the raw config key beside the field title |

`description`, `hint`, and option `labels` and `subtitles` support [plugin localization](./plugin-i18n.md).
<!-- #endregion controls -->

<!-- #region update -->
<span id="when-settings-change"></span>

## Saving and updating

For locally installed plugins, configuration is stored in `data/config/<plugin_directory_name>_config.json`. After updating `config.schema.json`, reload the plugin. AstrBot fills in defaults for new fields and removes fields that are no longer in the schema.
<!-- #endregion update -->
