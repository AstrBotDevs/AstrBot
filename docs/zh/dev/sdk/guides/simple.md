# 最小实例

<!--@include: ../../_shared/simple.md#intro-->

```python
from astrbot_plugin import MessageEvent, Star, on


class HelloPlugin(Star):
    @on.command("hello")
    async def hello(self, event: MessageEvent, name: str = "") -> str:
        return f"Hello, {name or event.message.sender.name}!"
```

重新运行 `astr dev plugin run`，或在 WebUI 中重载本地安装的插件。直接返回字符串就能回复当前消息，无需申请额外权限。

<!--@include: ../../_shared/simple.md#verify-->

1. **加载**　Runner 按 `runtime.entrypoint: main:HelloPlugin` 创建 `HelloPlugin` 实例。`Star` 提供 `self.context`、`self.config` 和 `self.logger`。
2. **匹配**　`@on.command("hello")` 注册指令名。AstrBot 匹配指令后，把用户输入的参数传给 `name`。省略时使用默认值。
3. **回复**　`event` 提供当前消息的快照。返回的字符串作为回复交给 AstrBot 发送。要组合文本和图片，请看[发送消息](./send-message.md)。

## 调用服务 {#services}

`self.context` 是插件调用 AstrBot 服务的入口。你会在后续示例中看到 `ctx`，它是 `self.context` 的简写。比如，先写 `ctx = self.context`，就能用 `await ctx.get_locale(event.umo)` 获取当前会话的语言。

| 你想做什么 | 从哪里开始 |
| --- | --- |
| 读取插件信息、配置和已授权的能力 | `ctx.plugin`、[`ctx.config`](./plugin-config.md)、[`ctx.capabilities`](./plugin-metadata.md#capabilities) |
| 发送消息、留存附件、等待回复 | [`ctx.messages`](./send-message.md)、[`ctx.assets`](./send-message.md#assets)、[`ctx.sessions`](./session-control.md) |
| 使用模型、运行 Agent、注册工具 | [`ctx.models`](./ai/models.md)、[`ctx.agent`](./ai/agent.md)、[`ctx.tools`](./ai/tools.md) |
| 管理对话、读取人格 | [`ctx.conversations`](./ai/conversations.md)、[`ctx.personas`](./ai/other.md) |
| 存储数据、生成图片 | [`ctx.storage`](./storage.md)、[`ctx.t2i`](./html-to-pic.md) |
| 查询插件、调用其他插件的服务、注册 Web 路由 | [`ctx.plugins`](./other.md)、[`ctx.service`](./plugin-services.md)、[`ctx.web`](./plugin-views/web-api.md) |

例如，[等待用户回复](./session-control.md)需要 `message.wait`。把下面的片段放在 `metadata.yaml` 顶层，与 `runtime` 同级。已有 `capabilities` 时请合并列表。

```yaml
capabilities:
  required:
    - id: message.wait
```

缺少必需权限时插件无法加载。可选功能可以在 `optional` 中声明，调用前用 `self.context.capabilities.has("message.wait")` 检查是否已授权。声明格式见[插件元数据](./plugin-metadata.md#capabilities)，具体权限见[权限速查表](./plugin-metadata.md#capability-list)。
