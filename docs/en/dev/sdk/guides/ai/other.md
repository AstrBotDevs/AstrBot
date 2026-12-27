# Personas

Resolve the session persona to see which one applies to a message. To inspect saved personas, look one up by ID or list them all. The SDK currently provides read-only access.

## Find the session persona

Request read access in the [example plugin](../ai.md) manifest, `metadata.yaml`.

```yaml
capabilities:
  required:
    - id: persona.read
```

Replace `main.py` with the following code, reload the plugin, and send `/mypersona`.

```python
from astrbot_plugin import MessageEvent, Star, on


class Main(Star):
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

`resolve_selected_persona()` takes a session address and a platform type. It returns the persona ID, a persona dictionary, and a flag for the default WebChat prompt. The example returns only the name to keep the system prompt out of the chat.

## Read saved personas

The following async methods are also available on `self.context.personas`.

| Method | Result |
| --- | --- |
| `get_persona(persona_id="support")` | A `Persona` snapshot, or a `ValueError` if the ID is missing |
| `get_all_personas()` | A list of saved `Persona` snapshots |

Use attributes such as `persona.persona_id` on these snapshots. For `persona.tools` and `persona.skills`, `None` means the persona imposes no restriction on available items, and an empty list disables all items.

See the [persona reference](https://astrbotdevs.github.io/astrbot-plugin-sdk/ref/personas/).
