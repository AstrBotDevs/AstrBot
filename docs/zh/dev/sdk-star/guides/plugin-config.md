# 插件配置

<!--@include: ../../_shared/plugin-config.md#intro-->

以下示例使用本地安装的插件。读取自己的配置无需额外权限。通过 WebSocket 连接远程 Runner 时，配置由宿主管理，仅在远程目录中添加 Schema 不会自动生成宿主表单。

<!--@include: ../../_shared/plugin-config.md#schema-->

将 `main.py` 替换为以下内容。`Star` 的类型参数描述插件接收的配置。此例只有字符串字段，也允许未收到配置时的 `None`。

```python
from astrbot_plugin import MessageEvent, Star, on


class HelloPlugin(Star[dict[str, str] | None]):
    @on.command("greet")
    async def greet(self, event: MessageEvent):
        greeting = (self.config or {}).get("greeting", "你好！")
        return event.plain_result(greeting)
```

<!--@include: ../../_shared/plugin-config.md#controls-->

<!--@include: ../../_shared/plugin-config.md#update-->

`self.config` 和 `self.context.config` 指向同一份值。在处理器中直接读取即可。Runner 收到更新时会先替换配置，再调用 `@lifecycle.config_changed`。如果需要刷新缓存，把 `lifecycle` 加入 `astrbot_plugin` 的导入列表，并在 `HelloPlugin` 类内添加以下方法。

```python
@lifecycle.config_changed
async def refresh(
    self, event: lifecycle.ConfigChangedEvent[dict[str, str] | None]
) -> None:
    if event.previous != event.current:
        self.logger.info("Greeting configuration updated")
```

直接修改内存中的字典不会写回宿主。请在 WebUI 中保存配置，用[插件存储](./storage.md)持久化插件自身的运行状态。

启动和停止时的处理方法见[插件生命周期](./hooks.md#lifecycle)。
