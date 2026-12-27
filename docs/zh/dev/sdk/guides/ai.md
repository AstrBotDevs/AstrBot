# AI

如果只需要根据一次输入生成答案，用 `self.context.models.chat()`。如果希望模型继续上次的对话、调用工具并根据结果继续推理，用 [Agent](./ai/agent.md)。

## 写一个术语解释指令

先在 AstrBot 中配置聊天模型。新建插件目录 `data/plugins/astrbot_plugin_glossary/`，放入下面两个文件。

在 `metadata.yaml` 中声明聊天权限。这里使用 `required`，未获得授权时插件不会加载。

```yaml
schema_version: 2
name: astrbot_plugin_glossary
desc: Explain a technical term
author: demo
version: 1.0.0
runtime:
  api: sdk
  entrypoint: main:Main
capabilities:
  required:
    - id: models.chat
```

在 `main.py` 中将指令参数交给模型，直接返回文本即可回复用户。

```python
from astrbot_plugin import Star, on


class Main(Star):
    @on.command("glossary")
    async def explain(self, term: str) -> str:
        reply = await self.context.models.chat(
            input=term,
            system_prompt="用一句话向初学者解释用户提供的技术术语。",
        )
        return reply.content or "模型没有返回文本。"
```

重载插件，发送 `/glossary API`。插件会把 `API` 作为输入，使用当前会话选择的聊天模型生成一句解释。指令直接返回回复，无需申请 `message.send`。

## 按任务选择接口

| 要完成的任务 | 接口或资源 | 所需权限 |
| --- | --- | --- |
| [生成回复、流式读取或做判断](./ai/models.md) | `models.chat()`、`models.decision` | `models.chat` 或 `models.decision` |
| [使用会话历史或给独立 Agent 配置专用工具](./ai/agent.md) | `agent.run_turn()`、`agent.create()` | `agent.run` |
| [向 AstrBot 注册工具](./ai/tools.md) | `@on.tool(...)`、`tools.register()` | `llm.tool.register` |
| [随插件提供 Skill](./ai/skill.md) | `skills/<name>/SKILL.md` | `skill.provide` |
| [读取或更新对话](./ai/conversations.md) | `conversations` | `conversation.read`、`conversation.write` 分别授权 |
| [查询会话使用的人格](./ai/other.md) | `personas` | `persona.read` |

表中的服务都从 `self.context` 访问。后续各页只列出相关的 `capabilities` 片段。尝试另一页的示例时，可以保留上述插件目录和 `main:Main` 入口，替换权限声明和 `main.py`，然后重载插件。
