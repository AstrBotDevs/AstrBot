# 模型

<!--@include: ../../../_shared/ai/models.md#intro-->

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


class GlossaryPlugin(Star):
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

- 在消息处理器中可以省略 `provider_id`，由 AstrBot 根据会话选择提供商。要带上之前的消息，传入 `messages` 元组。要沿用当前对话的历史并自动执行工具，请使用 [Agent](./agent.md)。
- 如果给 `chat()` 传入已注册的工具名，模型请求的工具调用位于 `reply.tool_calls`，由插件负责执行。

### 带上前一轮对话 {#model-context}

例如，用户先选了一个目的地，然后问「那里有什么值得一看的？」。在异步处理器中，把前一轮消息放入 `messages`，本轮问题放入 `input`，这样模型就知道「那里」指哪里。

```python
from astrbot_plugin.conversations import Message

reply = await self.context.models.chat(
    messages=(
        Message(role="user", content="Suggest a city in Japan."),
        Message(role="assistant", content="Try Kyoto."),
    ),
    input="What should I see there?",
)
```

### 查询模型提供商 {#providers}

`models.inspect` 默认授予。使用 `current_provider()` 查询会话正在使用的提供商，用 `list_providers()` 列出同类提供商。返回的 `ProviderInfo` 提供实例 ID、模型名等公开信息。将下面的片段放在 `/fact` 指令的异步方法中。

```python
chat_providers = await models.list_providers(kind=ProviderKind.CHAT)
tts_provider = await models.current_provider(kind=ProviderKind.TEXT_TO_SPEECH, umo=event.umo)
stt_provider = await models.current_provider(kind=ProviderKind.SPEECH_TO_TEXT, umo=event.umo)
```

还可用 `ProviderKind.EMBEDDING`、`ProviderKind.RERANK` 和 `ProviderKind.DECISION` 列出嵌入、重排序和判断提供商。

### 读取流式输出

将 `/fact` 方法中从 `reply =` 开始的部分替换为以下代码，保持方法内的缩进。先用 `await` 取得流，再用 `async for` 读取增量文本。这个示例把增量合并成一条回复。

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

<!--@include: ../../../_shared/ai/models.md#decision-->

在 `metadata.yaml` 中申请判断权限。

```yaml
capabilities:
  required:
    - id: models.decision
```

```python
from astrbot_plugin import Star, on


class GlossaryPlugin(Star):
    @on.command("isquestion")
    async def classify(self, text: str) -> str:
        is_question = await self.context.models.decision.yes_no(
            question="这段文字是在提问吗？",
            state=text,
            threshold=0.7,
        )
        return "是" if is_question else "否"
```

<!--@include: ../../../_shared/ai/models.md#questions-->

从 `astrbot_plugin.decision` 导入表中的问题类型。SDK 的判断接口接受文本和 JSON 数据。以下片段放在异步方法内。

```py
should_reply = await self.context.models.decision.yes_no(
    question="Should the assistant reply to this message?",
    state="I cannot log in. Every request returns 500.",
    threshold=0.7,
)

strategy = await self.context.models.decision.choose(
    question="Which reply strategy should be used?",
    criteria={"short": "A brief reply", "detailed": "A detailed reply"},
    state="The user asks for step-by-step troubleshooting.",
)
print(strategy.choice)
```

要同时判断用户是否求助、应该如何回复，可以把两个问题放在同一次 `ask()` 调用中。用自己的键名取回对应答案。

```python
from astrbot_plugin.decision import (
    DecisionBooleanAnswer,
    DecisionBooleanQuestion,
    DecisionChoiceAnswer,
    DecisionChoiceQuestion,
)

answers = await self.context.models.decision.ask(
    {
        "help": DecisionBooleanQuestion("Does the user need help?"),
        "style": DecisionChoiceQuestion(
            instructions="Which response format fits this request?",
            criteria={"short": "One sentence", "steps": "Step-by-step instructions"},
        ),
    },
    state="Please walk me through setting up my account.",
)
help_answer, style = answers["help"], answers["style"]
if isinstance(help_answer, DecisionBooleanAnswer) and isinstance(style, DecisionChoiceAnswer):
    print(help_answer.probability, style.choice)
```

## 其他模型调用 {#other-models}

下表中的 `models` 表示 `self.context.models`。先在 WebUI 配置对应提供商，再按需[申请权限](../plugin-metadata.md#capabilities)。每个调用都需要 `await`，也可以通过 `provider_id` 选定实例。

| 任务 | 调用 | 读取结果 | 权限 |
| --- | --- | --- | --- |
| 文本向量化 | `models.embed(input=("tea", "coffee"))` | `result.embeddings` 按输入顺序返回向量 | `models.embed` |
| 重排序 | `models.rerank(query="tea", documents=["tea", "coffee"], top_n=1)` | `result[0].index` 是原始文档索引，`.score` 是相关度 | `models.rerank` |
| 语音转文字 | `models.transcribe(audio=audio)`，传入音频资源引用或公开 URL | `result.text` | `models.transcribe` |
| 文字转语音 | `models.synthesize(text="Hello!")` | 音频资源引用 | `models.synthesize` |
