# AI

<!--@include: ../../_shared/ai.md#glossary-->

在 `metadata.yaml` 中声明聊天权限。这里使用 `required`，未获得授权时插件不会加载。

```yaml
schema_version: 2
name: astrbot_plugin_glossary
desc: Explain a technical term
author: demo
version: 1.0.0
runtime:
  api: sdk
  entrypoint: main:GlossaryPlugin
capabilities:
  required:
    - id: models.chat
```

在 `main.py` 中将指令参数交给模型，直接返回文本即可回复用户，无需申请 `message.send`。

```python
from astrbot_plugin import Star, on


class GlossaryPlugin(Star):
    @on.command("glossary")
    async def explain(self, term: str) -> str:
        reply = await self.context.models.chat(
            input=term,
            system_prompt="用一句话向初学者解释用户提供的技术术语。",
        )
        return reply.content or "模型没有返回文本。"
```

<!--@include: ../../_shared/ai.md#try-it-->

| 要完成的任务 | 接口或资源 | 所需权限 |
| --- | --- | --- |
| [生成回复、流式读取或做判断](./ai/models.md) | `models.chat()`、`models.decision` | `models.chat` 或 `models.decision` |
| [使用会话历史或给独立 Agent 配置专用工具](./ai/agent.md) | `agent.run_turn()`、`agent.create()` | `agent.run` |
| [向 AstrBot 注册工具](./ai/tools.md) | `@on.tool(...)`、`tools.register()` | `llm.tool.register` |
| [随插件提供 Skill](./ai/skill.md) | `skills/<name>/SKILL.md` | `skill.provide` |
| [读取或更新对话](./ai/conversations.md) | `conversations` | `conversation.read`、`conversation.write` 分别授权 |
| [查询会话使用的人格](./ai/other.md) | `personas` | `persona.read` |

表中的服务都从 `self.context` 访问。后续各页只列出相关的 `capabilities` 片段。尝试另一页的示例时，可以保留上述插件目录和 `main:GlossaryPlugin` 入口，替换权限声明和 `main.py`，然后重载插件。
