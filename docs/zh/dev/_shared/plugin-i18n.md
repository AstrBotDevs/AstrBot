<!-- #region reply -->
机器人回复跟随会话的系统语言，插件管理页和视图跟随使用者的 WebUI 语言。两个设置相互独立。

<span id="按会话语言回复"></span>

## 消息回复语言

在 **平台与消息 → 基本 → 系统语言** 设置 `platform_settings.locale`。`get_locale` 读取当前会话生效的配置，包括配置文件路由、会话覆盖和当前消息的配置快照，返回 `zh-CN` 或 `en-US`。缺失或不支持的值回退到 `zh-CN`。省略参数时使用当前消息的会话，没有当前消息时使用默认配置。插件负责提供翻译，内置插件的示例见各自目录下的 `i18n.py`。

用以下代码替换[最小实例](./simple.md)的 `main.py`，发送 `/greet`。
<!-- #endregion reply -->

<!-- #region translations -->
<span id="翻译-webui-文案"></span>

## 目录结构

```text
your_plugin/
  metadata.yaml
  config.schema.json
  .astrbot-plugin/
    i18n/
      zh-CN.json
      en-US.json
```

语言文件名使用 WebUI 的 locale，例如 `zh-CN.json`、`en-US.json`。文件内容必须是 JSON 对象。

当前语言缺少翻译、字段或语言文件时，AstrBot 会回退到默认文案：

- 插件名称、卡片短描述和描述回退到 [`metadata.yaml`](./plugin-metadata.md) 中的 `display_name`、`short_desc`、`desc`。
- 配置项文案回退到 [`config.schema.json`](./plugin-config.md) 中的 `description`、`hint`、`labels`、`subtitles`。
- 视图标题依次回退到默认标题、目录名，视图内文案可在代码中提供默认值。

## 元数据

`metadata` 用于覆盖插件在插件页展示的名称、卡片短描述和描述。

侧栏的插件分组标题、悬浮提示和使用插件名称的默认标题也会读取当前语言的 `metadata.display_name`，切换语言后立即更新。侧栏只接受非空字符串；翻译缺失、为空白或类型无效时，依次回退到原始 `display_name`、`name`。已有 `views.<视图名>.title` 优先于 `pages.<视图名>.title` 的解析规则不变；分组内没有有效标题的视图仍显示目录名。路由、置顶和展开状态使用稳定的插件 ID 或视图路径，不随名称翻译变化。

```json
{
  "metadata": {
    "display_name": "问候助手",
    "short_desc": "按昵称问好。",
    "desc": "根据当前会话的语言向发送者问好。"
  }
}
```

## 配置项

`config` 用于覆盖 `config.schema.json` 中的配置文案。结构按配置项名称嵌套。

例如 `config.schema.json`：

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

对应 `.astrbot-plugin/i18n/zh-CN.json`：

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

`options` 是配置保存值，不建议翻译。下拉框的展示文本请使用 `labels`。`subtitles` 用于选项下方的说明，并与 `options` 按索引对应。

## 插件可视化视图

`views` 用于覆盖插件 Dashboard 可视化视图的标题、描述和视图内自定义文案（`pages` 是其别名，保持兼容）。结构按视图目录名嵌套。

例如插件可视化视图目录：

```text
views/
  settings/
    index.html
```

对应 `.astrbot-plugin/i18n/zh-CN.json`：

```json
{
  "views": {
    "settings": {
      "title": "设置",
      "description": "管理这个插件的高级设置。",
      "save": "保存",
      "reset": "重置"
    }
  }
}
```

`title` 会用于侧边栏、WebUI 外壳标题和插件详情页中的视图组件名称，`description` 会用于插件详情页中的视图组件描述。其他字段由页面通过 bridge 自行读取：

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

`onContext()` 用于响应 WebUI 语言切换；监听后通常不需要刷新页面。

## 嵌套配置

如果 `config.schema.json` 中有 `object` 类型配置，翻译也按同样的字段结构继续嵌套。

```json
{
  "config": {
    "sub_config": {
      "name": {
        "description": "名称",
        "hint": "显示在消息中的名称。"
      }
    }
  }
}
```

## 模板列表

`template_list` 的模板名称和模板内字段也可以翻译。模板名称放在 `templates.<模板名>.name`，模板内字段继续往下嵌套。

```json
{
  "config": {
    "rules": {
      "description": "规则",
      "templates": {
        "default": {
          "name": "默认模板",
          "threshold": {
            "description": "阈值",
            "hint": "达到该值后触发规则。"
          }
        }
      }
    }
  }
}
```

## 完整示例

下面是一个真实配置项的英文翻译示例：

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

## 约束

插件国际化只读取 `.astrbot-plugin/i18n` 目录。语言文件必须使用嵌套 JSON 结构，不支持点号扁平 key。

## 响应用户切换语言

沿用[独立插件页面](./plugin-views/plugin-page.md)中的 `status` 视图。在 `.astrbot-plugin/i18n/zh-CN.json` 中加入以下内容，已有 `views` 时合并其中的字段。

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

在同一目录添加 `en-US.json`，提供对应的英文按钮文案。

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

在[独立插件页面](./plugin-views/plugin-page.md)的 `app.js` 末尾添加以下代码，复用已经就绪的 `bridge`。

```js
bridge.onContext(() => {
  document.querySelector("#ping").textContent = bridge.t("views.status.ping", "Ping")
})
```

重载插件并重新打开视图。切换 WebUI 语言，按钮会在「检查连接」和「Ping」之间切换。`bridge.t` 按当前语言、`zh-CN`、`en-US` 的顺序查找翻译，都缺失时才使用指定的回退文本。
<!-- #endregion translations -->
