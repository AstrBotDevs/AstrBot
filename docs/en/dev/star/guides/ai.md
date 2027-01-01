# AI

<!--@include: ../../_shared/ai.md#glossary-->

```yaml
name: astrbot_plugin_glossary
desc: Explain a technical term
author: demo
version: 1.0.0
```

In `main.py`, get the current chat provider ID and pass the command argument to `llm_generate()`.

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
            system_prompt="Explain the given technical term to a beginner in one sentence.",
        )
        yield event.plain_result(reply.completion_text or "The model returned no text.")
```

<!--@include: ../../_shared/ai.md#try-it-->

| Task | API or resource |
| --- | --- |
| [Generate text or make decisions](./ai/models.md) | `llm_generate()`, `decision` |
| [Use chat history or give a custom agent private tools](./ai/agent.md) | `agent.run_turn()`, `tool_loop_agent()` |
| [Register tools with AstrBot](./ai/tools.md) | `@filter.llm_tool(...)`, `add_llm_tools()` |
| [Bundle a skill](./ai/skill.md) | `skills/<name>/SKILL.md` |
| [Read or update conversations](./ai/conversations.md) | `conversations` |
| [Look up and manage personas](./ai/other.md) | `persona_manager` |

Access these services through `self.context`. Keep the `metadata.yaml` above when trying later examples. For each complete example, replace `main.py` and reload the plugin.
