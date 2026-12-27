# 插件国际化

机器人回复跟随会话的系统语言，插件管理页和视图跟随使用者的 WebUI 语言。两个设置相互独立。

## 按会话语言回复

用以下代码替换[最小实例](./simple.md)的 `main.py`，发送 `/greet`。`session.locale` 默认授予，无需额外声明。

```python
from astrbot_plugin import MessageEvent, Star, on


class Main(Star):
    @on.command("greet")
    async def greet(self, event: MessageEvent):
        locale = await self.context.get_locale(event.umo)
        greeting = "Hello!" if locale == "en-US" else "你好！"
        return event.plain_result(greeting)
```

`get_locale` 接收 SDK 的 `UMO` 对象。省略参数时使用当前消息的会话。没有当前消息时使用默认配置。宿主根据生效的 `platform_settings.locale` 返回 `zh-CN` 或 `en-US`，缺失或不支持的值回退到 `zh-CN`。插件负责提供对应的翻译。

## 翻译 WebUI 文案

在插件目录下创建 `.astrbot-plugin/i18n/zh-CN.json`。其他语言使用对应的文件名，例如 `en-US.json`。每份文件是一个 JSON 对象。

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

- `metadata` 提供插件名称和介绍的翻译，缺失字段回退到 `metadata.yaml` 中的默认文案。
- `config` 按 [`config.schema.json`](./plugin-config.md) 的字段结构组织。下拉框用 `labels` 翻译选项文本，保留 `options` 里的实际值。
- `views` 的键对应视图目录名。`title` 和 `description` 会用于 WebUI，其他键可以在视图中自行读取。

## 响应用户切换语言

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
