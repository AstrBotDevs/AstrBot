<!-- #region welcome -->
欢迎来到 AstrBot 插件开发指南！本章节将引导您如何开发 AstrBot 插件。在我们开始之前，希望你能具备以下基础知识：

1. 有一定的 Python 编程经验。
2. 有一定的 Git、GitHub 使用经验。
<!-- #endregion welcome -->

<!-- #region check -->
现在，试着在聊天软件中向机器人发送 `/hello`。如果你的昵称是 Moon，机器人会回复 `Hello, Moon!`。
<!-- #endregion check -->

<!-- #region next -->
## 继续开发 {#next}

接下来，你可以跟着[最小实例](./guides/simple.md)给 `/hello` 加一个参数，也可以直接跳到你感兴趣的章节。

- [插件元数据](./guides/plugin-metadata.md)列出 `metadata.yaml` 的完整结构、支持平台和版本要求。
- [事件处理](./guides/listen-message-event.md)介绍什么时候用[指令](./guides/commands.md)、[监听器](./guides/listeners.md)或[事件钩子](./guides/hooks.md)。
- [发送消息](./guides/send-message.md)介绍如何回复文字、图片和其他消息。
- [插件配置](./guides/plugin-config.md)让用户在 WebUI 中修改问候语。
- [AI](./guides/ai.md)介绍如何调用模型、运行 Agent 和注册工具。
<!-- #endregion next -->

<!-- #region hello-sdk -->
```python
from astrbot_plugin import MessageEvent, Star, on


class HelloPlugin(Star):
    @on.command("hello")
    async def greet(self, event: MessageEvent):
        yield event.plain_result(f"Hello, {event.message.sender.name}!")
```
<!-- #endregion hello-sdk -->

<!-- #region hello-star -->
```python
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Star


class HelloPlugin(Star):
    @filter.command("hello")
    async def greet(self, event: AstrMessageEvent):
        """Greet the sender."""
        yield event.plain_result(f"Hello, {event.get_sender_name()}!")
```
<!-- #endregion hello-star -->
