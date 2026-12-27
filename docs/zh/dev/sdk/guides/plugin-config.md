# 插件配置

在本地插件根目录放置 `config.schema.json`，AstrBot 会据此生成 WebUI 表单。用户保存配置后，插件可以在 `self.config` 中读取这些值。读取自己的配置无需额外权限。

## 在 WebUI 修改问候语

在[最小实例](./simple.md)的 `metadata.yaml` 旁新建 `config.schema.json`。这里用 `type` 选择单行文本控件，`description` 指定表单中的名称，`default` 提供初始值。

```json
{
  "greeting": {
    "type": "string",
    "description": "问候语",
    "default": "你好！"
  }
}
```

将 `main.py` 替换为以下内容。`Star` 的类型参数描述插件接收的配置。此例只有字符串字段，也允许未收到配置时的 `None`。

```python
from astrbot_plugin import MessageEvent, Star, lifecycle, on


class Main(Star[dict[str, str] | None]):
    @on.command("greet")
    async def greet(self, event: MessageEvent):
        greeting = (self.config or {}).get("greeting", "你好！")
        return event.plain_result(greeting)

    @lifecycle.config_changed
    async def refresh(
        self, event: lifecycle.ConfigChangedEvent[dict[str, str] | None]
    ) -> None:
        if event.previous != event.current:
            self.logger.info("Greeting configuration updated")
```

重载插件，发送 `/greet` 查看初始回复。在 WebUI 的**插件**页面打开插件配置，修改问候语并保存。再发送 `/greet`，检查回复是否变为新值。

![WebUI 中的问候语配置](../../star/guides/images/plugin-config-minimal.png)

两种插件共用 WebUI 控件。更多 `config.schema.json` 写法见 [In-Process 指南的控件示例](../../star/guides/plugin-config.md#string)，包括下拉框、开关和模型选择器。SDK 中读取配置的方式见本页。

## 配置何时更新

- AstrBot 优先加载 `config.schema.json`。仅当它不存在时，才回退到 `_conf_schema.json`。
- `self.config` 和 `self.context.config` 指向同一份值。Runner 收到更新时会先替换配置，再调用 `@lifecycle.config_changed`。可以用 `event.previous` 和 `event.current` 比较新旧配置。只在处理器中读取当前值时，可以省略这个回调。
- 对本地插件，配置保存在主机的 `data/config/<插件目录名>_config.json`。直接修改内存中的字典不会写回主机。请在 WebUI 保存设置，插件自己的运行状态用[插件存储](./storage.md)持久化。

[查看生命周期 API](https://astrbotdevs.github.io/astrbot-plugin-sdk/ref/lifecycle/)
