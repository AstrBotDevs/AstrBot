<!-- #region welcome -->
欢迎来到 AstrBot 插件开发指南！本章节将引导您如何开发 AstrBot 插件。在我们开始之前，希望你能具备以下基础知识：

1. 有一定的 Python 编程经验。
2. 有一定的 Git、GitHub 使用经验。
<!-- #endregion welcome -->

<!-- #region create -->
## 创建插件 {#create}

接下来，我们会在本地 AstrBot 项目的 `data/plugins/` 目录中创建和调试插件。

请先安装 Git、Python 3.12 或更高版本和 uv。我们先把 AstrBot 克隆到本地，再为插件创建一个目录。如果你已经有了 AstrBot 的源码，在项目根目录下执行最后一条命令就可以了。

```sh
git clone https://github.com/AstrBotDevs/AstrBot
cd AstrBot
mkdir -p data/plugins/astrbot_plugin_hello
```
<!-- #endregion create -->

<!-- #region files -->
用你喜欢的编辑器打开 AstrBot 项目，找到 `data/plugins/astrbot_plugin_hello/`。我们先在这里准备两个文件。

```text
AstrBot/data/plugins/astrbot_plugin_hello/
├── main.py
└── metadata.yaml
```
<!-- #endregion files -->

<!-- #region run -->
## 运行和调试 {#run}

回到 AstrBot 项目根目录，按[源码部署指南](../../deploy/astrbot/cli.md)启动 AstrBot。首次运行可使用以下命令。

```sh
uv sync
uv run main.py
```
<!-- #endregion run -->

<!-- #region check -->
现在，试着在聊天软件中向机器人发送 `/hello`。如果你的昵称是 Moon，机器人会回复 `Hello, Moon!`。

修改代码后，打开 WebUI 的**插件 → 已安装**，在插件卡片上点击刷新图标重载。如果卡片显示**加载失败**，查看错误信息，修复后再次重载。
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
