<!-- #region intro -->
Resolve the session persona to see which one applies to a message. To inspect saved personas, look one up by ID or list them all.

## Find the session persona {#session-persona}
<!-- #endregion intro -->

<!-- #region read -->
`resolve_selected_persona()` takes a session address and a platform type. It returns the persona ID, a persona dictionary, and a flag for the default WebChat prompt. The example returns only the name to keep the system prompt out of the chat.

## Read saved personas {#saved-personas}

| Async method | Result |
| --- | --- |
| `get_persona(persona_id="support")` | A `Persona` object. A missing ID raises `ValueError`. |
| `get_all_personas()` | A list of saved `Persona` objects |

Read attributes such as `persona.persona_id` on these objects. For `persona.tools` and `persona.skills`, `None` means the persona imposes no restriction on available items, and an empty list disables all items.
<!-- #endregion read -->
