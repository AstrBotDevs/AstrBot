# 用 SDK 开发插件

收到 `/hello` 时，用发送者的昵称回复一声问候。这个插件只需要一个 Python 文件和一份插件清单。

::: tip 先确认运行环境
SDK 仍处于技术预览阶段。请使用 **Python 3.12 或更高版本**，按[测试环境指南](https://astrbotdevs.github.io/astrbot-plugin-sdk/testing-guide/)准备支持 SDK Bridge 的 AstrBot。如果现有插件导入的是 `astrbot.api`，请切换到 [In-Process](../star/plugin-new.md)。
:::

## 创建插件

在 AstrBot 安装目录下创建 `data/plugins/astrbot_plugin_hello/`，将下面两个文件放进去。

```text
astrbot_plugin_hello/
├── main.py
└── metadata.yaml
```

### 注册指令

在 `main.py` 中，用 `@on.command("hello")` 注册指令。处理器收到 `MessageEvent` 后，用 `yield` 返回文本回复。

```python
from astrbot_plugin import MessageEvent, Star, on


class Main(Star):
    @on.command("hello")
    async def hello(self, event: MessageEvent):
        yield event.plain_result(f"Hello, {event.message.sender.name}!")
```

### 声明入口 {#plugin-metadata}

在 `metadata.yaml` 中指定运行方式和插件入口。将 `author` 换成自己的名字。

```yaml
schema_version: 2
name: astrbot_plugin_hello
author: AstrBot
version: 1.0.0
desc: 按昵称向发送者问好
runtime:
  api: sdk
  entrypoint: main:Main
```

AstrBot 通过 `schema_version: 2` 和 `runtime.api: sdk` 识别 SDK 插件。Runner 按照 `main:Main` 从 `main.py` 加载 `Main` 类。若改了文件名或类名，记得同步更新入口。

## 验证第一条回复

在 WebUI 中重载插件，或重启 AstrBot。打开 WebChat，发送 `/hello`。如果你的昵称是 Moon，就会收到 `Hello, Moon!`。

收不到回复时，先检查插件是否启用，再核对加载日志中的入口和 Runner 版本。插件运行环境与 Core 分开，第三方依赖需要在插件自己的 [`pyproject.toml`](https://astrbotdevs.github.io/astrbot-plugin-sdk/metadata-v2/#选择-sdk-包版本) 中声明。

## 继续开发

- [理解最小实例](./guides/simple.md) · 认识消息事件、插件上下文和权限。
- [接收消息](./guides/listen-message-event.md)和[发送消息](./guides/send-message.md) · 给指令添加参数，构造不同类型的回复。
- [调用模型与智能体](./guides/ai.md) · 生成文本、注册工具、管理对话。
- [SDK API 参考](https://astrbotdevs.github.io/astrbot-plugin-sdk/ref/) · 查阅从源码生成的签名、参数和示例。
