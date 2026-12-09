# Other APIs

## Persona Manager

`PersonaManager` is responsible for unified loading, caching, and providing CRUD interfaces for all Personas, while maintaining compatibility with the legacy persona format (v3) from before AstrBot 4.x.  
During initialization, it automatically reads all personas from the database and generates v3-compatible data for seamless use with legacy code.

```py
persona_mgr = self.context.persona_manager
```

### Main Methods

> [!IMPORTANT]
> All methods below are asynchronous (`async def`) and must be called with `await`.

#### `async get_persona(persona_id: str) -> Persona`

- **Usage**
  Get persona data by persona ID.
- **Arguments**
  - `persona_id: str` – Persona ID
- **Returns**
  `Persona` – Persona data
- **Raises**
  `ValueError` – Raised when `persona_id` does not exist

#### `async get_all_personas() -> list[Persona]`

- **Usage**  
  Retrieve all personas from the database at once.
- **Returns**  
  `list[Persona]` – Persona list, may be empty

#### `async create_persona(persona_id, system_prompt, begin_dialogs=None, tools=None, skills=None, custom_error_message=None, folder_id=None, sort_order=0) -> Persona`

- **Usage**
  Create a new persona, write it to the database, and refresh the cache.
- **Arguments**
  - `persona_id: str` – New unique persona ID (**`"default"` is reserved and cannot be created or deleted**)
  - `system_prompt: str` – System prompt
  - `begin_dialogs: list[str] | None` – Optional opening dialogs (even count, alternating user/assistant)
  - `tools: list[str | dict] | None` – Optional allowed tools: `None` = all tools, `[]` = disable all; accepts flat tool names or scoped selection dicts (shown below)
  - `skills: list[str | dict] | None` – Optional allowed skills (same semantics as `tools`)
  - `custom_error_message: str | None` – Optional custom error message shown to end users on agent failures
  - `folder_id: str | None` – Optional target folder UUID (`PersonaFolder.folder_id`)
  - `sort_order: int` – Optional display sort order (default `0`)
- **Returns**
  `Persona` – Newly created persona object
- **Raises**
  `ValueError` – If `persona_id` already exists or equals `"default"`

Scoped selection dict format for `tools` and `skills` (invalid dicts are silently ignored):

```python
{
    "kind": "tool",          # "tool" or "skill"
    "source": "plugin",      # tool: "plugin" | "mcp" | "astrbot"; skill: "plugin" | "local"
    "source_id": "author/plugin_name",  # plugin_id for "plugin", server name for "mcp", None for "astrbot"/"local"
    "items": ["tool_name"],  # list[str] member names (raw tool name without mcp__<srv>__ prefix for mcp), or None for all items from that source
}
```

#### `async update_persona(persona_id, system_prompt=None, begin_dialogs=None, tools=NOT_GIVEN, skills=NOT_GIVEN, custom_error_message=NOT_GIVEN) -> Persona`

- **Usage**
  Update fields of an existing persona and synchronize to the database and cache.
- **Arguments**
  - `persona_id: str` – Persona ID to update (`"default"` may be updated)
  - `system_prompt: str | None` / `begin_dialogs: list[str] | None` – `None` leaves the field unchanged
  - `tools` / `skills` / `custom_error_message` – **Default sentinel is `NOT_GIVEN` (unchanged); explicitly passing `None` clears the DB column to `NULL` (allowing all tools/skills or clearing the custom error message)**
- **Returns**
  `Persona` – Updated persona object
- **Raises**
  `ValueError` – If `persona_id` doesn't exist

#### `async delete_persona(persona_id: str) -> None`

- **Usage**
  Delete the specified persona from the database and cache (cannot delete `"default"`).
- **Arguments**
  - `persona_id: str` – Persona ID to delete
- **Raises**
  `ValueError` – If `persona_id` doesn't exist or equals `"default"`

#### `async get_default_persona_v3(umo: str | MessageSession | None = None) -> Personality`

- **Usage**
  Resolve the default persona in v3 format (`Personality` is a `TypedDict` accessed via `p["prompt"]`), falling back to `DEFAULT_PERSONALITY` if unset or missing.

#### `async resolve_selected_persona(*, umo: str | MessageSession, platform_name: str) -> tuple[str | None, Personality | None, bool]`

Resolves the effective persona for a session, returning sentinel values that callers should handle explicitly:

```python
persona_id, personality, is_chatui_default = (
    await self.context.persona_manager.resolve_selected_persona(
        umo=event.unified_msg_origin,
        platform_name=event.get_platform_name(),
    )
)
if personality is not None:
    prompt = personality["prompt"]
elif is_chatui_default:
    # WebChat with no explicit override returns ("_chatui_default_", None, True)
    prompt = None
elif persona_id == "[%None]":
    # Explicitly disabled persona returns ("[%None]", None, False)
    prompt = ""
```

### Persona Folders & Sort Order

`PersonaFolder` is identified by `folder_id: str` (a UUID string). Always pass `folder.folder_id`—not the integer DB `id`—to folder methods:

```python
pm = self.context.persona_manager
folder = await pm.create_folder(name="Roleplay", description="RP personas", sort_order=1)
await pm.move_persona_to_folder("my_persona", folder.folder_id)

# Nested folder tree; each node has folder_id, name, parent_id, description, sort_order, children
tree = await pm.get_folder_tree()

# Batch sort update; each item requires id, type ("persona" | "folder"), and sort_order
await pm.batch_update_sort_order([
    {"id": folder.folder_id, "type": "folder", "sort_order": 0},
    {"id": "my_persona", "type": "persona", "sort_order": 0},
])
```

> [!NOTE]
> - `get_folders(parent_id=None)` returns **root folders only**; call `get_all_folders()` for all folders.
> - `delete_folder(folder_id)` does **not** delete personas or subfolders; it moves direct personas and direct child folders back to root.
> - In `update_folder(folder_id, name=None, parent_id=NOT_GIVEN, description=NOT_GIVEN, sort_order=None)`, passing `parent_id=None` or `description=None` clears that field, whereas omitting leaves it unchanged.

::: details Persona / Personality Type Definition

```py
class Persona(TimestampMixin, SQLModel, table=True):
    """Persona is a set of instructions for LLMs to follow.

    It can be used to customize the behavior of LLMs.
    """

    __tablename__: str = "personas"

    id: int | None = Field(
        primary_key=True,
        sa_column_kwargs={"autoincrement": True},
        default=None,
    )
    persona_id: str = Field(max_length=255, nullable=False)
    system_prompt: str = Field(sa_type=Text, nullable=False)
    begin_dialogs: list | None = Field(default=None, sa_type=JSON)
    """a list of strings, each representing a dialog to start with"""
    tools: list | None = Field(default=None, sa_type=JSON)
    """None means use ALL tools for default, empty list means no tools, otherwise a list of tool names."""
    skills: list | None = Field(default=None, sa_type=JSON)
    """None means use ALL skills for default, empty list means no skills, otherwise a list of skill names."""
    custom_error_message: str | None = Field(default=None, sa_type=Text)
    """Optional custom error message sent to end users when the agent request fails."""
    folder_id: str | None = Field(default=None, max_length=36)
    """Folder ID, or None if placed in the root directory."""
    sort_order: int = Field(default=0)
    """Display sort order."""

    __table_args__ = (
        UniqueConstraint(
            "persona_id",
            name="uix_persona_id",
        ),
    )


class Personality(TypedDict):
    """LLM Persona class.

    Starting from v4.0.0 and later, it's recommended to use the Persona class above. Additionally, the mood_imitation_dialogs field has been deprecated.
    """

    prompt: str
    name: str
    begin_dialogs: list[str]
    mood_imitation_dialogs: list[str]
    """Mood imitation dialog preset. Deprecated since v4.0.0 and later."""
    tools: list[str | dict] | None
    """Tool list. None means use all tools, empty list means don't use any tools"""
    skills: list[str | dict] | None
    """Skills list. None means use all skills, empty list means don't use any skills"""
    custom_error_message: str | None
    """Optional custom error reply message shown to end users on agent failures."""
```

:::
