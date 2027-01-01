# 插件元数据

<!--@include: ../../_shared/plugin-metadata.md#intro-->

```yaml
schema_version: 2
name: astrbot_plugin_hello
desc: "An AstrBot plugin for hello"
author: "zhangsan"
version: "0.1.0"

runtime:
  api: sdk
  entrypoint: main:HelloPlugin
  language: python

capabilities:
  required:
    - id: message.wait
  optional:
    - id: message.send
      scope: {}

display_name: 问候助手
short_desc: 按昵称向发送者问好。
repo: https://github.com/zhangsan/astrbot_plugin_hello
category: utility
tags: [hello, greeting]
social_link: https://github.com/zhangsan
support_platforms: [telegram, discord]
astrbot_version: ">=4.31,<5"
dependencies:
  lisi/astrbot_plugin_profile: ">=1,<2"

contributors:
  - name: Alice
    contact:
      email: plugins@example.org
      homepage: https://alice.example.org
  - name: Bob
links:
  homepage: https://example.org/plugin
  issues: https://github.com/zhangsan/astrbot_plugin_hello/issues
  documentation: https://example.org/docs
  community: https://example.org/community
  funding:
    github: https://github.com/sponsors/zhangsan
    afdian: https://afdian.com/a/zhangsan
    open_collective: https://opencollective.com/your-project
    buy_me_a_coffee: https://buymeacoffee.com/zhangsan
    patreon: https://www.patreon.com/zhangsan
    ko_fi: https://ko-fi.com/zhangsan
    custom:
      - https://example.org/support

views:
  - name: greeting
    target: plugin_page
    title: 问候设置
    description: 配置问候语
    icon: views/greeting/icon.svg
    version: 1
```

<!--@include: ../../_shared/plugin-metadata.md#fields-->

SDK 的 `name` 必须是合法的 Python 标识符，不能包含连字符或使用 Python 关键字。

SDK 还接受可选的 `i18n` 对象。要翻译 WebUI 中的插件信息，请在 `.astrbot-plugin/i18n/` 中提供语言文件，见[插件国际化](./plugin-i18n.md)。

## 运行方式和入口 {#runtime}

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `schema_version` | 是 | 整数 `2`，表示元数据格式版本。 |
| `runtime.api` | 是 | 固定为 `sdk`。AstrBot 结合此字段和 `schema_version` 识别 SDK 插件。 |
| `runtime.entrypoint` | 是 | 格式为 `<模块>:<类名>`。`main:HelloPlugin` 指向插件根目录下 `main.py` 中的 `HelloPlugin` 类。 |
| `runtime.language` | 否 | 默认 `python`，目前只有 Python Runner 可用。 |

`runtime` 只接受上面三个子字段。改动模块名或类名后，同步修改 `runtime.entrypoint`，然后在 WebUI 中重载插件。如果代码中定义的是 `class Main(Star)`，入口应写成 `main:Main`。

## 能力权限 {#capabilities}

普通指令回复无需额外权限，可省略 `capabilities` 或写成 `capabilities: {}`。如需申请权限，用上例中的权限块替换空对象。每个权限 ID 只能出现一次。

- `required` 是必需权限列表。上例用 `message.wait` [等待回复](./session-control.md)，未获授权时插件无法加载。
- `optional` 是可选权限列表。没有 `message.send` 时插件仍可启动。调用[主动发送](./send-message.md)前，用 `self.context.capabilities.has("message.send")` 检查权限。
- 每一项都必须填写 `id`。`scope` 是可选的范围限制，默认为 `{}`。例如，`plugin.reload` 的 `scope.targets` 可以列出目标插件 ID，但实际能操作哪些目标仍由宿主授权。

### 权限速查表 {#capability-list}

你只需要声明插件实际用到的权限。`assets.transfer`、`storage.kv`、`session.locale` 和 `models.inspect` 默认授予。检查某项权限时，用 `self.context.capabilities.has("message.send")`。要查看授权范围，可以用 `grant = self.context.capabilities.get("plugin.reload")`，确认 `grant` 不为 `None` 后读取 `grant.scope`。

| 用途 | 权限 ID |
| --- | --- |
| [监听普通消息](./listeners.md) | `message.receive` |
| [主动发送或即时发送](./send-message.md#proactive)、[等待回复](./session-control.md) | `message.send`、`message.wait` |
| [观察和修改即将发出的消息](./hooks.md) | `message.observe`、`message.modify` |
| [观察模型和工具调用、修改可写的内容](./hooks.md) | `llm.observe`、`llm.modify` |
| [查询模型、生成回复和做判断](./ai/models.md) | `models.inspect`、`models.chat`、`models.decision` |
| [语音转文字、文字转语音、向量化和重排序](./ai/models.md) | `models.transcribe`、`models.synthesize`、`models.embed`、`models.rerank` |
| [运行 Agent](./ai/agent.md)、[注册工具](./ai/tools.md)、[提供 Skill](./ai/skill.md) | `agent.run`、`llm.tool.register`、`skill.provide` |
| [读取、修改对话](./ai/conversations.md)和[读取人格](./ai/other.md) | `conversation.read`、`conversation.write`、`persona.read` |
| [传输资源](./send-message.md#assets)、[存储数据](./storage.md)、[读取会话语言](./plugin-i18n.md) | `assets.transfer`、`storage.kv`、`session.locale` |
| [生成图片](./html-to-pic.md)、[注册 Web 路由](./plugin-views/web-api.md) | `render.image`、`web.route` |
| [提供服务和调用服务](./plugin-services.md) | `service.provide`、`service.call` |
| [查询插件](./other.md#plugins)、重载获准的目标插件 | `plugin.inspect`、`plugin.reload` |

同一行列出多种操作时，权限与操作按顺序对应。例如，只需要等待回复时，申请 `message.wait` 即可。要先主动发出提问，再等待回答，还需要 `message.send`。

<!--@include: ../../_shared/plugin-metadata.md#reference-->
