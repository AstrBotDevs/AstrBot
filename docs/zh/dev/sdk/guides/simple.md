# 最小实例

在[第一个插件](../plugin-new.md#plugin-metadata)的基础上，让 `/hello` 接受一个可选的名字。保留 `metadata.yaml`，用以下代码替换 `main.py`。

```python
from astrbot_plugin import MessageEvent, Star, on


class Main(Star):
    @on.command("hello")
    async def hello(self, event: MessageEvent, name: str = "") -> str:
        return f"Hello, {name or event.message.sender.name}!"
```

重载插件后，先发送 `/hello Moon`，再发送 `/hello`。第一条回复是 `Hello, Moon!`，第二条使用你的昵称。直接返回字符串即可回复当前消息，无需申请额外权限。

## 一条指令怎样执行

1. **加载**　Runner 按 `runtime.entrypoint: main:Main` 创建 `Main` 实例。`Star` 提供 `self.context`、`self.config` 和 `self.logger`。
2. **匹配**　`@on.command("hello")` 注册指令名。AstrBot 匹配指令后，把用户输入的参数传给 `name`。省略时使用默认值。
3. **回复**　`event` 提供当前消息的快照。返回的字符串作为回复交给 AstrBot 发送。要组合文本和图片，请看[发送消息](./send-message.md)。

## 调用服务

用 [`self.context`](https://astrbotdevs.github.io/astrbot-plugin-sdk/ref/context/) 访问 Host 提供的服务。后续示例中的 `ctx` 表示 `self.context`。

例如，[等待用户回复](./session-control.md)需要 `message.wait`。把下面的片段放在 `metadata.yaml` 顶层，与 `runtime` 同级。已有 `capabilities` 时请合并列表。

```yaml
capabilities:
  required:
    - id: message.wait
```

缺少必需权限时插件无法加载。可选功能可以在 `optional` 中声明，调用前用 `self.context.capabilities.has("message.wait")` 检查是否已授权。完整列表见[权限与服务](https://astrbotdevs.github.io/astrbot-plugin-sdk/capabilities-v1/)。
