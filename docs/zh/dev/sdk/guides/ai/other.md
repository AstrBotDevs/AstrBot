# 人格

<!--@include: ../../../_shared/ai/other.md#intro-->

在[示例插件](../ai.md)的 `metadata.yaml` 中申请读取权限。

```yaml
capabilities:
  required:
    - id: persona.read
```

将 `main.py` 替换为以下代码，重载后发送 `/mypersona`。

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
            return "正在使用 WebChat 的默认提示词。"
        return "当前会话没有选中人格。"
```

<!--@include: ../../../_shared/ai/other.md#read-->

SDK 通过 `self.context.personas` 提供只读访问。把下面的片段放入异步方法，可以列出已保存的人格，并检查是否存在名为 `support` 的人格。

```python
personas = self.context.personas
saved = await personas.get_all_personas()
ids = [persona.persona_id for persona in saved]
try:
    support = await personas.get_persona(persona_id="support")
except ValueError:
    support = None
```

返回值是读取时的快照。管理员在 WebUI 修改人格后，需要重新查询才能拿到最新设置。
