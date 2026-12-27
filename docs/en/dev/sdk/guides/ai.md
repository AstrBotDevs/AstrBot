# AI

Use `self.context.models.chat()` for a single answer based on the input you supply. Use an [agent](./ai/agent.md) to continue a conversation or to execute tools and use their results.

## Build a glossary command

Configure a chat model in AstrBot. Create `data/plugins/astrbot_plugin_glossary/` and add the following two files.

Declare the chat capability in `metadata.yaml`. Listing it under `required` means the plugin will only load if AstrBot grants it.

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

In `main.py`, pass the command argument to the model and return the answer as text.

```python
from astrbot_plugin import Star, on


class Main(Star):
    @on.command("glossary")
    async def explain(self, term: str) -> str:
        reply = await self.context.models.chat(
            input=term,
            system_prompt="Explain the given technical term to a beginner in one sentence.",
        )
        return reply.content or "The model returned no text."
```

Reload the plugin and send `/glossary API`. The plugin sends `API` to the chat model selected for this session and asks for a one-sentence explanation. Returning a reply from a command requires no `message.send` capability.

## Choose an API by task

| Task | API or resource | Capability |
| --- | --- | --- |
| [Generate or stream text and make decisions](./ai/models.md) | `models.chat()`, `models.decision` | `models.chat` or `models.decision` |
| [Use chat history or give an independent agent private tools](./ai/agent.md) | `agent.run_turn()`, `agent.create()` | `agent.run` |
| [Register tools with AstrBot](./ai/tools.md) | `@on.tool(...)`, `tools.register()` | `llm.tool.register` |
| [Bundle a skill](./ai/skill.md) | `skills/<name>/SKILL.md` | `skill.provide` |
| [Read or update conversations](./ai/conversations.md) | `conversations` | Separate grants for `conversation.read` and `conversation.write` |
| [Look up the session persona](./ai/other.md) | `personas` | `persona.read` |

Access these services through `self.context`. The following guides show only the relevant `capabilities` section. To try another example, keep the same directory and `main:Main` entry point, replace the capability declaration and `main.py`, then reload the plugin.
