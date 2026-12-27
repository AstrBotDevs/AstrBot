# 处理消息事件

用户明确输入指令时，用 `@on.command`。要匹配普通聊天内容，用 `@on.message`，并声明 `message.receive` 权限。每个处理方法只加一个入口装饰器。

## 带参数的指令

下面两份示例可以分别替换[最小实例](./simple.md)的 `main.py`。保留 `metadata.yaml` 中的 `main:Main` 入口。

```python
from astrbot_plugin import MessageEvent, Star, on


class Main(Star):
    @on.command("math add", aliases=("math plus",))
    async def add(self, event: MessageEvent, left: int, right: int = 2):
        return event.plain_result(str(left + right))
```

发送 `/math add 3` 会得到 `5`。发送 `/math plus 3 4` 会得到 `7`。指令路径用空格分组，别名需要包含相同的父路径 `math`。

AstrBot 根据类型注解转换业务参数，支持 `str`、`int`、`float` 和 `bool`。转换失败时不会调用处理方法。需要消息事件时，把 `event: MessageEvent` 写在 `self` 后面。即便通过别名调用，`event.command.path` 仍是注册路径，`event.command.arguments` 包含转换后的值和补齐的默认值。

## 监听普通消息

将下面的权限合并到 `metadata.yaml`，然后重载插件。这个例子只响应私聊中的 `ping`，无需输入指令前缀。

```yaml
capabilities:
  required:
    - id: message.receive
```

```python
from astrbot_plugin import MessageEvent, Star, on
from astrbot_plugin.events import MessageType
from astrbot_plugin.results import Propagation


class Main(Star):
    @on.message(message_types={MessageType.PRIVATE}, regex=r"^ping$")
    async def ping(self, event: MessageEvent):
        return event.plain_result("Pong!", propagation=Propagation.STOP)
```

AstrBot 在把消息发给插件前就完成筛选。不同条件要同时满足，同一集合内任一值匹配即可。省略某个条件表示不限制该项。

| 条件 | 如何匹配 |
| --- | --- |
| `message_types` | 消息类型，例如 `MessageType.GROUP` 表示群聊 |
| `platforms` | 适配器类型，对应 `event.platform.type`，与平台实例 ID 有别 |
| `roles` | 发送者角色。`astrbot_plugin.events.SenderRole.MEMBER` 不包含管理员 |
| `regex` | 对去掉首尾空白的消息文本匹配正则，仅用于 `@on.message` |

多个处理器都匹配时，`priority` 值越大越先运行。默认回复后事件继续传播。上例显式指定 `Propagation.STOP`，回复后停止传播。只想停止传播时，可以 `return event.stop()`。

## 从事件读取数据

- `event.message.sender.id` 和 `event.message.sender.name` 分别是发送者 ID 和昵称。
- `event.get_message_str()` 返回 AstrBot 处理过的文本。按顺序读取图片、提及等内容时，请遍历 `event.message.chain`。
- `event.umo` 标识消息会话，可以用于[主动发送](./send-message.md)或[等待回复](./session-control.md)。

要观察模型请求或工具调用，使用[流程钩子](https://astrbotdevs.github.io/astrbot-plugin-sdk/ref/hooks/)。所有入口参数见[事件注册](https://astrbotdevs.github.io/astrbot-plugin-sdk/ref/on/)。
