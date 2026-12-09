# 插件配置

在插件目录中定义 `_conf_schema.json`，AstrBot 会根据它生成 WebUI 配置表单，并把配置传给插件。

## 最小示例

在[插件模板](./simple.md)中添加 `_conf_schema.json`：

```json
{
  "greeting": {
    "type": "string",
    "description": "问候语",
    "default": "你好！"
  }
}
```

在 `main.py` 中接收并读取配置：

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

重载插件，在 WebUI 的 **插件** 页面打开该插件的配置。修改问候语后点击 **保存并关闭**，发送 `/greet` 即可收到配置中的回复。

![最小示例的 WebUI 配置表单](./images/plugin-config-minimal.png)

## 控件示例

以下每个 JSON 示例都是一份完整的 `_conf_schema.json`。可以单独使用，也可以将需要的配置项合并到同一个文件中。

### 单行文本 {#string}

使用 `string` 保存一行文字。

```json
{
  "nickname": {
    "type": "string",
    "description": "助手名称",
    "default": "AstrBot"
  }
}
```

![单行文本](./images/plugin-config-string.png)

### 多行文本 {#text}

使用 `text` 显示多行输入框。

```json
{
  "reply_template": {
    "type": "text",
    "description": "回复模板",
    "default": "你好！\n请告诉我你需要什么帮助。"
  }
}
```

![多行文本](./images/plugin-config-text.png)

### 数字输入 {#number}

`int` 保存整数，`float` 保存小数。

```json
{
  "retries": {
    "type": "int",
    "description": "重试次数",
    "default": 3
  },
  "timeout": {
    "type": "float",
    "description": "超时时间（秒）",
    "default": 2.5
  }
}
```

![数字输入](./images/plugin-config-number.png)

### 开关 {#bool}

`bool` 保存 `true` 或 `false`。

```json
{
  "enabled": {
    "type": "bool",
    "description": "启用自动回复",
    "default": true
  }
}
```

![开关](./images/plugin-config-bool.png)

### 密码输入 {#secret}

为 `string` 添加 `secret: true` 可遮罩内容；字符串 `list` 也支持此字段。遮罩不加密保存的值，示例密钥为虚构数据。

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

![密码输入](./images/plugin-config-secret.png)

### 单选下拉框 {#select}

`options` 定义保存值，`labels` 定义显示名称，`subtitles` 提供选项说明；三者按位置对应。截图展示展开后的选项。

```json
{
  "reply_mode": {
    "type": "string",
    "description": "回复风格",
    "default": "short",
    "options": [
      "short",
      "detailed"
    ],
    "labels": [
      "简短",
      "详细"
    ],
    "subtitles": [
      "适合快速问答",
      "提供步骤与解释"
    ]
  }
}
```

![单选下拉框](./images/plugin-config-select.png)

### 多选下拉框 {#multiselect}

`list` 配合 `options` 显示多选下拉框，保存选项值列表。

```json
{
  "channels": {
    "type": "list",
    "description": "启用范围",
    "default": [
      "private"
    ],
    "options": [
      "private",
      "group"
    ],
    "labels": [
      "私聊",
      "群聊"
    ]
  }
}
```

![多选下拉框](./images/plugin-config-multiselect.png)

### 复选框组 {#checkbox}

在多选配置上添加 `render_type: "checkbox"` 可直接展示复选框。

```json
{
  "channels": {
    "type": "list",
    "description": "启用范围",
    "default": [
      "private"
    ],
    "render_type": "checkbox",
    "options": [
      "private",
      "group"
    ],
    "labels": [
      "私聊",
      "群聊"
    ]
  }
}
```

![复选框组](./images/plugin-config-checkbox.png)

### 滑块 {#slider}

`int` 和 `float` 可通过 `slider` 指定最小值、最大值与步长。

```json
{
  "temperature": {
    "type": "float",
    "description": "随机程度",
    "default": 0.7,
    "slider": {
      "min": 0,
      "max": 2,
      "step": 0.1
    }
  }
}
```

![滑块](./images/plugin-config-slider.png)

### 字符串列表 {#list}

不设置 `options` 时，`list` 提供列表编辑器，可添加或删除字符串。截图展示点击“添加更多”后的编辑器。

```json
{
  "keywords": {
    "type": "list",
    "description": "触发词",
    "default": [
      "AstrBot",
      "help"
    ]
  }
}
```

![字符串列表](./images/plugin-config-list.png)

### 代码编辑器 {#editor}

`editor_mode` 将文本输入替换为代码编辑器。`editor_language` 指定语法高亮，`editor_theme` 可选 `vs-light` 或 `vs-dark`；保存值仍为字符串。

```json
{
  "payload": {
    "type": "text",
    "description": "请求内容",
    "default": "{\n  \"temperature\": 0.7\n}",
    "editor_mode": true,
    "editor_language": "json",
    "editor_theme": "vs-light"
  }
}
```

![代码编辑器](./images/plugin-config-editor.png)

### 文件上传 {#file}

`file` 保存上传文件的路径列表（单文件上限 `500 MiB`，同名覆盖），`file_types` 指定允许的扩展名。运行时 `self.config["reference_files"]` 中存储的是**相对于 `StarTools.get_data_dir()` 的 POSIX 路径列表**（如 `["files/reference_files/doc.pdf"]`），读取文件时必须先与插件数据目录拼接：

```python
from astrbot.api.star import StarTools

data_dir = StarTools.get_data_dir()  # data/plugin_data/<metadata.name>
for rel_path in self.config["reference_files"]:
    full_path = data_dir / rel_path
```

截图展示打开后的上传窗口。

```json
{
  "reference_files": {
    "type": "file",
    "description": "参考文件",
    "default": [],
    "file_types": [
      "pdf",
      "txt"
    ]
  }
}
```

![文件上传](./images/plugin-config-file.png)

### 配置分组 {#object}

`object.items` 定义子字段（**`items` 为必填键**，省略会在加载配置时抛 `KeyError`）。`collapsed: true` 让分组默认收起，点击标题可展开；截图为展开状态。最外层配置对象不能折叠。

```json
{
  "advanced": {
    "type": "object",
    "description": "高级设置",
    "collapsed": true,
    "items": {
      "timeout": {
        "type": "int",
        "description": "超时时间（秒）",
        "default": 30
      },
      "retries": {
        "type": "int",
        "description": "重试次数",
        "default": 3
      }
    }
  }
}
```

![配置分组](./images/plugin-config-object.png)

### 键值对编辑器 {#dict}

`dict` 允许用户添加键值对；可选的 `template_schema` 为常用键提供类型与默认值（支持 `string`、`int`/`float`/`number`、`bool`/`boolean` 与 `options` 下拉；清空字段值会从保存的字典中移除该键；用户手动新增的自定义键可能保存字符串、数字、布尔值或解析后的 JSON `dict`/`list`）。截图展示打开后的编辑器。

```json
{
  "headers": {
    "type": "dict",
    "description": "自定义请求头",
    "default": {
      "X-App": "demo"
    },
    "template_schema": {
      "X-App": {
        "type": "string",
        "description": "应用标识",
        "default": "demo"
      }
    }
  }
}
```

![键值对编辑器](./images/plugin-config-dict.png)

### 模板列表 {#template-list}

`templates` 定义可重复添加的结构，`display_item` 指定列表摘要字段（仅支持 `type: "string"` 字段，支持指向单层嵌套 `object` 的点路径）。模板内最多渲染 1 层嵌套 `object`；插件升级后新增的模板字段不会在加载旧配置时自动回填到已有条目，读取条目时建议使用 `entry.get(...)`。截图展示添加一条模板并展开后的状态；保存的条目会带有 `__template_key` 标识。

```json
{
  "rules": {
    "type": "template_list",
    "description": "自动回复规则",
    "default": [],
    "templates": {
      "keyword": {
        "name": "关键词回复",
        "display_item": "keyword",
        "items": {
          "keyword": {
            "type": "string",
            "description": "关键词",
            "default": "help"
          },
          "reply": {
            "type": "text",
            "description": "回复内容",
            "default": "请描述你遇到的问题。"
          }
        }
      }
    }
  }
}
```

![模板列表](./images/plugin-config-template-list.png)

保存后的 `rules` 示例：

```json
{
  "rules": [
    {
      "__template_key": "keyword",
      "keyword": "help",
      "reply": "请描述你遇到的问题。"
    }
  ]
}
```

### 模型选择器 {#provider}

单选菜单按类型列出已配置的提供商，字段保存所选提供商实例的 ID（多选对话模型可使用 `select_providers` 配合 `type: "list"`）。除了下例中的对话、语音识别和语音合成，`_special` 还支持：

- `select_provider_embedding`：嵌入
- `select_provider_rerank`：重排序
- `select_provider_decision`：判断

```json
{
  "chat_model": {
    "type": "string",
    "description": "对话模型",
    "default": "",
    "_special": "select_provider"
  },
  "chat_models": {
    "type": "list",
    "description": "多个对话模型",
    "default": [],
    "_special": "select_providers"
  },
  "stt_model": {
    "type": "string",
    "description": "语音识别模型",
    "default": "",
    "_special": "select_provider_stt"
  },
  "tts_model": {
    "type": "string",
    "description": "语音合成模型",
    "default": "",
    "_special": "select_provider_tts"
  }
}
```

截图展示对话模型选择菜单，候选项为演示数据。

![模型选择器](./images/plugin-config-provider.png)

### 人格选择器 {#persona}

从已有的人格中选择，保存人格 ID。截图中的人格为演示数据。

```json
{
  "persona": {
    "type": "string",
    "description": "人格",
    "default": "",
    "_special": "select_persona"
  }
}
```

![人格选择器](./images/plugin-config-persona.png)

### 知识库选择器 {#knowledge}

知识库支持多选，应使用 `type: "list"`。字段保存的是**知识库名称列表（`kb_name`，而非 `kb_id`）**，可直接传给 `context.kb_manager.retrieve(..., kb_names=self.config["knowledge_bases"])` 或 `get_kb_by_name()`。截图中的知识库为演示数据。

```json
{
  "knowledge_bases": {
    "type": "list",
    "description": "知识库",
    "default": [],
    "_special": "select_knowledgebase"
  }
}
```

![知识库选择器](./images/plugin-config-knowledge.png)

### 用户选择器 {#sender}

按昵称或 ID 搜索已记录的用户，保存用户 ID 列表。没有搜索结果时可手动添加 ID。截图中的用户为演示数据。

```json
{
  "users": {
    "type": "list",
    "description": "指定用户",
    "default": [],
    "_special": "sender_id"
  }
}
```

![用户选择器](./images/plugin-config-sender.png)

### 会话选择器 {#umo}

保存完整的 UMO 列表。单选时改用 `type: "string"` 和 `default: ""`，返回一个 UMO 字符串。支持手动输入未记录的 UMO，截图中的会话为演示数据。

```json
{
  "sessions": {
    "type": "list",
    "description": "目标会话",
    "default": [],
    "_special": "umo"
  }
}
```

![会话选择器](./images/plugin-config-umo.png)

## 通用字段

每个配置项都必须指定 `type`（支持：`int`、`float`、`bool`、`string`、`text`、`list`、`object`、`dict`、`template_list`、`file`）。以下字段可按需添加：

| 字段 | 最低版本 | 用途 |
| --- | --- | --- |
| `description` | `v3.4.15` | 在表单中显示的名称 |
| `default` | `v3.4.15` | 未配置时使用的默认值，类型应与 `type` 一致 |
| `hint` | `v3.4.15` | 配置项的补充说明 |
| `obvious_hint` | `v3.4.15` | 设为 `true` 时在 `hint` 前添加 `‼️` 高亮提示 |
| `invisible` | `v3.4.15` | 设为 `true` 时不在 WebUI 中显示 |
| `condition` | `v4.0.0` | 条件显示字典，例如 `{"enabled": true}`，仅当同层所有对应键严格相等时显示（在嵌套 `object` 或 `template_list` 中只能引用当前层字段，不可跨层引用根字段） |
| `collapsed` | `v4.30.0` | 用于 `object` 分组，设为 `true` 时默认折叠收起 |

> [!TIP]
> 较新控件的最低 AstrBot 版本：`editor_mode`（`>= v3.5.10`）、`_special` / `condition`（`>= v4.0.0`）、`slider`（`>= v4.9.2`）、`template_list`（`>= v4.10.4`）、`file`（`>= v4.13.0`）、`dict`（`>= v4.26.8`，动态键保留自 `v4.28.0`）、`secret` 掩码（`>= v4.28.0`）、`subtitles`（`>= v4.29.1`）、`collapsed`（`>= v4.30.0`）。请在 `metadata.yaml` 的 `astrbot_version` 中声明相应下限。

`description`、`hint` 和选项的 `labels`、`subtitles` 支持[插件国际化](./plugin-i18n.md)。

## 保存与更新

`AstrBotConfig` 可像字典一样读取和修改。需要从插件中保存修改时，调用 `save_config()`（异步处理器中推荐使用非阻塞的 `await save_config_async()`，`>= v4.26.7`）：

```python
self.config["greeting"] = "欢迎回来！"
self.config.save_config()
# 或在异步方法中：
# await self.config.save_config_async()
```

配置文件保存在 `data/config/<插件目录名>_config.json`。更新 `_conf_schema.json` 后重载插件，AstrBot 会为新增配置项补充默认值，并移除 Schema 中已删除的配置项。

> [!WARNING]
> **`AstrBotConfig` 运行时注意点**：
> - 若插件根目录**没有** `_conf_schema.json`，AstrBot 实例化时不会传入 `config` 参数，建议构造函数写成 `def __init__(self, context: Context, config: AstrBotConfig | None = None)`。
> - `save_config(replace_config=...)` / `save_config_async(replace_config=...)` 内部执行 `dict.update()` 合并而非整份替换；若将某配置项写为 `None`，下次加载时完整性校验会将其重置为 schema 默认值。
> - 在 WebUI 中保存配置会自动热重载插件，而 Python 中调用 `save_config()` 不会触发重载。
