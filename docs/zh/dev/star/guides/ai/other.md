# 其他

## 人格设定管理器

`PersonaManager` 负责统一加载、缓存并提供所有人格（Persona）的增删改查接口，同时兼容 AstrBot 4.x 之前的旧版人格格式（v3）。  
初始化时会自动从数据库读取全部人格，并生成一份 v3 兼容数据，供旧代码无缝使用。

```py
persona_mgr = self.context.persona_manager
```

### 主要方法

> [!IMPORTANT]
> 下方方法均为异步方法（`async def`），调用时必须使用 `await`。

#### `async get_persona(persona_id: str) -> Persona`

- __Usage__
  根据人格 ID 获取人格数据。
- __Arguments__
  - `persona_id: str` – 人格 ID
- __Returns__
  `Persona` – 人格数据
- __Raises__
  `ValueError` – 当指定 `persona_id` 不存在时抛出

#### `async get_all_personas() -> list[Persona]`

- __Usage__  
  一次性获取数据库中所有人格。
- __Returns__  
  `list[Persona]` – 人格列表，可能为空

#### `async create_persona(persona_id, system_prompt, begin_dialogs=None, tools=None, skills=None, custom_error_message=None, folder_id=None, sort_order=0) -> Persona`

- __Usage__
  新建人格并立即写入数据库，成功后自动刷新本地缓存。
- __Arguments__
  - `persona_id: str` – 新人格 ID（唯一；**`"default"` 为保留 ID，禁止创建或删除**）
  - `system_prompt: str` – 系统提示词
  - `begin_dialogs: list[str] | None` – 可选，开场对话（偶数条，user/assistant 交替）
  - `tools: list[str | dict] | None` – 可选，允许使用的工具列表；`None`=全部工具，`[]`=禁用全部；除平铺工具名字符串外，也支持按来源分组的字典项（见下方格式）
  - `skills: list[str | dict] | None` – 可选，允许使用的 Skill 列表；语义同 `tools`
  - `custom_error_message: str | None` – 可选，Agent 请求失败时优先展示给用户的自定义提示
  - `folder_id: str | None` – 可选，所属文件夹的 `PersonaFolder.folder_id`（UUID 字符串）
  - `sort_order: int` – 可选，排序权重，默认 `0`
- __Returns__
  `Persona` – 新建后的人格对象
- __Raises__
  `ValueError` – 若 `persona_id` 已存在或为 `"default"`

`tools` / `skills` 中的分组字典项格式如下（不合格式的字典会被静默忽略）：

```python
{
    "kind": "tool",          # "tool" 或 "skill"
    "source": "plugin",      # tool: "plugin" | "mcp" | "astrbot"；skill: "plugin" | "local"
    "source_id": "author/plugin_name",  # "plugin" 填 plugin_id，"mcp" 填 server 名；"astrbot"/"local" 填 None
    "items": ["tool_name"],  # list[str] 成员名（mcp 填不含 mcp__<srv>__ 前缀的原始工具名），或 None 表示该来源全部项
}
```

#### `async update_persona(persona_id, system_prompt=None, begin_dialogs=None, tools=NOT_GIVEN, skills=NOT_GIVEN, custom_error_message=NOT_GIVEN) -> Persona`

- __Usage__
  更新现有人格的任意字段，并同步到数据库与缓存。
- __Arguments__
  - `persona_id: str` – 待更新的人格 ID（允许更新 `"default"`）
  - `system_prompt: str | None` / `begin_dialogs: list[str] | None` – 为 `None` 表示不修改
  - `tools` / `skills` / `custom_error_message` – **默认哨兵为 `NOT_GIVEN`（不修改）；显式传入 `None` 会将该列清空为 `NULL`（恢复允许全部工具/技能或清空自定义报错）**
- __Returns__
  `Persona` – 更新后的人格对象
- __Raises__
  `ValueError` – 若 `persona_id` 不存在

#### `async delete_persona(persona_id: str) -> None`

- __Usage__
  删除指定人格，同时清理数据库与缓存（禁止删除 `"default"`）。
- __Arguments__
  - `persona_id: str` – 待删除的人格 ID
- __Raises__
  `ValueError` – 若 `persona_id` 不存在或为 `"default"`

#### `async get_default_persona_v3(umo: str | MessageSession | None = None) -> Personality`

- __Usage__
  根据当前会话配置，获取应使用的默认人格（v3 格式 `Personality`，注意它是 `TypedDict`，用下标 `p["prompt"]` 访问）。
  若配置未指定或指定的人格不存在，则回退到 `DEFAULT_PERSONALITY`。

#### `async resolve_selected_persona(*, umo: str | MessageSession, platform_name: str) -> tuple[str | None, Personality | None, bool]`

按会话配置解析实际生效人格，返回值包含三个常见哨兵分支：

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
    # WebChat 未显式覆写人格时返回 ("_chatui_default_", None, True)
    prompt = None
elif persona_id == "[%None]":
    # 当前会话显式禁用人格时返回 ("[%None]", None, False)
    prompt = ""
```

### 人格文件夹与排序管理

`PersonaFolder` 的主键标识是 `folder_id: str`（UUID 字符串），**所有文件夹方法均须传入 `folder.folder_id` 而非整型数据库 `id`**：

```python
pm = self.context.persona_manager
folder = await pm.create_folder(name="角色扮演", description="RP 人格分组", sort_order=1)
await pm.move_persona_to_folder("my_persona", folder.folder_id)

# 获取嵌套文件夹树，每节点含 folder_id / name / parent_id / description / sort_order / children
tree = await pm.get_folder_tree()

# 批量更新排序：每项必须含 id、type("persona" | "folder")、sort_order，缺键项会被静默跳过
await pm.batch_update_sort_order([
    {"id": folder.folder_id, "type": "folder", "sort_order": 0},
    {"id": "my_persona", "type": "persona", "sort_order": 0},
])
```

> [!NOTE]
> - `get_folders(parent_id=None)` 仅返回根目录下的文件夹；获取全部分组请用 `get_all_folders()`。
> - `delete_folder(folder_id)` **不会**删除人格或子文件夹，而是将其下直接人格和子文件夹移回根目录。
> - `update_folder(folder_id, name=None, parent_id=NOT_GIVEN, description=NOT_GIVEN, sort_order=None)` 中，显式传 `parent_id=None` 会移回根目录、传 `description=None` 会清空描述；省略则保持不变。

::: details Persona / Personality 类型定义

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
    """所属文件夹ID，NULL 表示在根目录"""
    sort_order: int = Field(default=0)
    """排序顺序"""

    __table_args__ = (
        UniqueConstraint(
            "persona_id",
            name="uix_persona_id",
        ),
    )


class Personality(TypedDict):
    """LLM 人格类。

    在 v4.0.0 版本及之后，推荐使用上面的 Persona 类。并且， mood_imitation_dialogs 字段已被废弃。
    """

    prompt: str
    name: str
    begin_dialogs: list[str]
    mood_imitation_dialogs: list[str]
    """情感模拟对话预设。在 v4.0.0 版本及之后，已被废弃。"""
    tools: list[str | dict] | None
    """工具列表。None 表示使用所有工具，空列表表示不使用任何工具"""
    skills: list[str | dict] | None
    """Skills 列表。None 表示使用所有 Skills，空列表表示不使用任何 Skills"""
    custom_error_message: str | None
    """可选的人格自定义报错回复信息。配置后将优先发送给最终用户。"""
```

:::
