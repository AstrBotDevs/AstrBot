# AI

<!--@include: ../../_shared/ai.md#glossary-->

```yaml
name: astrbot_plugin_glossary
desc: Explain a technical term
author: demo
version: 1.0.0
```

在 `main.py` 中先获取当前会话的模型提供商 ID，再把指令参数交给 `llm_generate()`。

```python
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Star


class GlossaryPlugin(Star):
    @filter.command("glossary")
    async def explain(self, event: AstrMessageEvent, term: str):
        provider_id = await self.context.get_current_chat_provider_id(
            event.unified_msg_origin
        )
        reply = await self.context.llm_generate(
            chat_provider_id=provider_id,
            prompt=term,
            system_prompt="用一句话向初学者解释用户提供的技术术语。",
        )
        yield event.plain_result(reply.completion_text or "模型没有返回文本。")
```

<!--@include: ../../_shared/ai.md#try-it-->

| 要完成的任务 | 接口或资源 |
| --- | --- |
| [生成回复或做判断](./ai/models.md) | `llm_generate()`、`decision` |
| [使用会话历史或给自定义 Agent 配置专用工具](./ai/agent.md) | `agent.run_turn()`、`tool_loop_agent()` |
| [向 AstrBot 注册工具](./ai/tools.md) | `@filter.llm_tool(...)`、`add_llm_tools()` |
| [随插件提供 Skill](./ai/skill.md) | `skills/<name>/SKILL.md` |
| [读取或更新对话](./ai/conversations.md) | `conversations` |
| [查询和管理人格](./ai/other.md) | `persona_manager` |

通过 `self.context` 访问这些服务。后续示例可以沿用上面的 `metadata.yaml`。尝试完整示例时，替换 `main.py` 并重载插件。
