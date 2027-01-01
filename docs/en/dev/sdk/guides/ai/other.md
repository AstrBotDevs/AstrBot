# Personas

<!--@include: ../../../_shared/ai/other.md#intro-->

Request read access in the [example plugin](../ai.md) manifest, `metadata.yaml`.

```yaml
capabilities:
  required:
    - id: persona.read
```

Replace `main.py` with the following code, reload the plugin, and send `/mypersona`.

```python
from astrbot_plugin import MessageEvent, Star, on


class GlossaryPlugin(Star):
    @on.command("mypersona")
    async def my_persona(self, event: MessageEvent) -> str:
        personas = self.context.personas
        _, selected, webchat_default = await personas.resolve_selected_persona(
            umo=event.umo,
            platform_name=event.platform.type,
        )
        if selected is not None:
            return selected["name"]
        if webchat_default:
            return "Using the default WebChat prompt."
        return "No persona selected for this chat."
```

<!--@include: ../../../_shared/ai/other.md#read-->

The SDK provides read-only snapshots through `self.context.personas`. Use this snippet inside an async method to list saved personas and check for a persona named `support`.

```python
personas = self.context.personas
saved = await personas.get_all_personas()
ids = [persona.persona_id for persona in saved]
try:
    support = await personas.get_persona(persona_id="support")
except ValueError:
    support = None
```

A snapshot captures the settings at the time of the call. Query again after an administrator edits a persona in the WebUI.
