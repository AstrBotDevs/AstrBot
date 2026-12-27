# 人格

要知道这条消息使用了哪个人格，请按会话查询。要查看管理员已保存的人格，请按 ID 查询或列出全部人格。SDK 目前提供只读接口。

## 查询当前会话的人格

在[示例插件](../ai.md)的 `metadata.yaml` 中申请读取权限。

```yaml
capabilities:
  required:
    - id: persona.read
```

将 `main.py` 替换为以下代码，重载后发送 `/mypersona`。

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
            return "正在使用 WebChat 的默认提示词。"
        return "当前会话没有选中人格。"
```

`resolve_selected_persona()` 使用会话地址和平台类型，依次返回人格 ID、人格字典和是否使用 WebChat 默认提示词。示例只返回名称，避免把系统提示词发给聊天用户。

## 读取已保存的人格

`self.context.personas` 还提供以下异步方法。

| 方法 | 结果 |
| --- | --- |
| `get_persona(persona_id="support")` | 返回指定人格的 `Persona` 快照，找不到时抛出 `ValueError` |
| `get_all_personas()` | 返回已保存的 `Persona` 列表 |

快照使用 `persona.persona_id` 等属性。对 `persona.tools` 和 `persona.skills`，`None` 表示人格不限制可用项，空列表表示全部禁用。

参阅[人格参考](https://astrbotdevs.github.io/astrbot-plugin-sdk/ref/personas/)。
