# 最小实例

一个标准的 AstrBot 插件至少包含 `metadata.yaml` 和 `main.py` 两个文件。在 `main.py` 中继承 `Star` 类即可被 AstrBot 自动识别（自 `v3.5.20` 起不再需要 `@register` 装饰器）。

## 最小可运行 `main.py`

```python
from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star


class MyPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig | None = None):
        super().__init__(context)
        self.config = config

    async def initialize(self) -> None:
        """插件激活时异步调用，适合初始化异步客户端或启动后台任务。"""
        self.logger.info("MyPlugin initialized")

    @filter.command("helloworld")
    async def helloworld(self, event: AstrMessageEvent):
        """打招呼示例指令"""
        user_name = event.get_sender_name()
        logger.info("Triggered helloworld command")
        yield event.plain_result(f"Hello, {user_name}!")

    async def terminate(self) -> None:
        """插件停用、卸载或重载时异步调用，用于释放连接和取消后台任务。"""
        self.logger.info("MyPlugin terminated")
```

## 核心对象与生命周期速查

| 概念 | 说明 |
| --- | --- |
| `Star` | 所有插件的父类；继承即自动注册，自带 `self.context`、`self.logger`、`self.name`、KV 存储与文转图方法 |
| `Context` | 插件与 AstrBot Core 交互的上下文，可访问模型、Agent、对话、配置、平台适配器、Web API 等 |
| `AstrMessageEvent` | 单条消息或交互事件对象，提供发送者、群号、消息链、回复构造与传播控制方法；原始平台消息在 `event.message_obj` |
| `initialize()` / `terminate()` | 异步生命周期钩子。后台任务请在 `initialize()` 中使用 `asyncio.create_task()` 创建，并在 `terminate()` 中取消（不要再使用已废弃的 `context.register_task()` 或 `__del__()`） |
| `self.logger` / `astrbot.api.logger` | 分插件隔离日志器（`>= v4.26.8`），可在 WebUI 单独调整该插件的日志级别。请勿直接 `from astrbot import logger` |

> [!TIP]
> - 所有事件处理函数（Handler）都必须定义在 `Star` 子类内，消息处理器前两个参数固定为 `(self, event: AstrMessageEvent)`。
> - 插件入口文件必须命名为 `main.py`；业务代码较长时可拆到同目录其他 `.py` 模块并在 Handler 中调用。
> - 如果插件根目录存在 `_conf_schema.json`，AstrBot 会在实例化时把 `AstrBotConfig` 作为第二个参数传入 `__init__(self, context, config)`。

> [!WARNING]
> **生命周期两个常见注意点**：
> 1. **`terminate()` 必须直接定义在具体 `Star` 子类上**：框架通过 `star_cls_type.__dict__` 查找 `terminate`，从自定义基类/Mixin 继承的 `terminate()` 不会被调用；且不要同时定义 `__del__()`（`__del__` 优先级高于 `terminate`，共存时会跳过 `terminate()`）。
> 2. **冷启动 vs 热重载的初始化顺序**：冷启动时 `Star.__init__()` 与 `Star.initialize()` **早于**模型 Provider 与消息平台初始化（此时 `context.get_all_providers()` 和 `context.platform_manager.get_insts()` 为空），而 `@filter.on_astrbot_loaded()` 在冷启动就绪后触发、**热重载时不会触发**。若初始化逻辑依赖模型或平台，请同时在两处做幂等处理，或延迟到消息处理器首次调用时获取：
>
> ```python
> class MyPlugin(Star):
>     async def initialize(self) -> None:
>         if self.context.platform_manager.get_insts():
>             await self._setup_after_boot()  # 热重载路径
>
>     @filter.on_astrbot_loaded()
>     async def on_boot(self) -> None:
>         await self._setup_after_boot()  # 冷启动路径（确保幂等）
> ```

## 下一步

- 监听指令、过滤器与生命周期钩子：[接收消息事件](./listen-message-event.md)
- 发送富媒体、主动推送与按钮：[发送消息](./send-message.md)
- 添加 WebUI 配置面板：[插件配置](./plugin-config.md)
- 查阅全部公开接口与引入版本：[插件 API 与版本速查](./api-reference.md)
