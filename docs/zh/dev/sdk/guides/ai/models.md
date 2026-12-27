# 模型

`self.context.models` 可以查询提供商、发起单次模型调用或做结构化判断。以下两个示例分别使用[术语解释插件](../ai.md)的目录和 `main:Main` 入口。

## 对话模型 {#chat-models}

在 `metadata.yaml` 中申请聊天权限。

```yaml
capabilities:
  required:
    - id: models.chat
```

将以下内容放在 `main.py`，重载后发送 `/fact 月球`。示例先查询当前会话选中的提供商，以便在没有配置时提示用户。

```python
from astrbot_plugin import MessageEvent, Star, on
from astrbot_plugin.llm import ProviderKind


class Main(Star):
    @on.command("fact")
    async def fact(self, event: MessageEvent, topic: str) -> str:
        models = self.context.models
        provider = await models.current_provider(
            kind=ProviderKind.CHAT, umo=event.umo
        )
        if provider is None:
            return "请先配置聊天模型。"

        reply = await models.chat(
            input=f"分享一条关于 {topic} 的冷知识。",
            provider_id=provider.id,
        )
        return reply.content or "模型没有返回文本。"
```

- `current_provider()` 和 `list_providers(kind=ProviderKind.CHAT)` 返回提供商的公开信息，只需要默认授予的 `models.inspect`。调用时传入的是实例 ID `provider.id`。
- 在消息处理器中可以省略 `provider_id`，由 AstrBot 根据会话选择提供商。要带上之前的消息，传入 `messages` 元组。要沿用当前对话的历史并自动执行工具，请使用 [Agent](./agent.md)。
- 如果给 `chat()` 传入已注册的工具名，模型请求的工具调用位于 `reply.tool_calls`，由插件负责执行。

### 读取流式输出

将上面方法中从 `reply =` 开始的部分替换为以下代码，保持方法内的缩进。先用 `await` 取得流，再用 `async for` 读取增量文本。这个示例把增量合并成一条回复。

```python
stream = await models.chat(
    input=f"分享一条关于 {topic} 的冷知识。",
    provider_id=provider.id,
    streaming=True,
)
parts: list[str] = []
async for chunk in stream:
    parts.append(chunk.delta)
return "".join(parts) or "模型没有返回文本。"
```

如果中途会 `break` 或 `return`，从 `contextlib` 导入 `aclosing`，用 `async with aclosing(stream):` 包住循环，退出时会及时关闭流。

## 判断模型 {#decision-models}

先配置判断模型。在 `metadata.yaml` 中使用独立的判断权限。

```yaml
capabilities:
  required:
    - id: models.decision
```

将 `main.py` 替换为以下内容，重载后发送 `/isquestion 现在几点了？`。当肯定答案的概率达到阈值时，`yes_no()` 返回 `True`。

```python
from astrbot_plugin import Star, on


class Main(Star):
    @on.command("isquestion")
    async def classify(self, text: str) -> str:
        is_question = await self.context.models.decision.yes_no(
            question="这段文字是在提问吗？",
            state=text,
            threshold=0.7,
        )
        return "是" if is_question else "否"
```

在多个选项中选择时用 `choose()`，通过返回值的 `.choice` 读取结果。要对同一段材料批量提问，用 `ask()`。

完整签名和示例见[模型调用](https://astrbotdevs.github.io/astrbot-plugin-sdk/ref/models/)和[结构化决策](https://astrbotdevs.github.io/astrbot-plugin-sdk/ref/decisions/)。
