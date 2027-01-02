# Models

<!--@include: ../../../_shared/ai/models.md#intro-->

Request chat access in `metadata.yaml`.

```yaml
capabilities:
  required:
    - id: models.chat
```

Put the following code in `main.py`, reload the plugin, and send `/fact Moon`. The command checks for a selected provider so it can tell the user when none is configured.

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
            return "Configure a chat model first."

        reply = await models.chat(
            input=f"Give me one fun fact about {topic}.",
            provider_id=provider.id,
        )
        return reply.content or "The model returned no text."
```

- In a message handler, omit `provider_id` to let AstrBot choose the provider for the session. Pass a tuple of previous messages in `messages` for context. Use an [agent](./agent.md) to reuse conversation history and execute tools automatically.
- When you pass registered tool names to `chat()`, your plugin handles any calls the model requests in `reply.tool_calls`.

### Include a previous exchange {#model-context}

Imagine the user picked a destination and now asks “What should I see there?” Inside an async handler, pass the previous exchange in `messages` and the new question in `input` so the model can resolve “there”.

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

### Inspect model providers {#providers}

The default `models.inspect` grant lets you look up the selected provider with `current_provider()` and list configured providers of a kind with `list_providers()`. `ProviderInfo` exposes public information such as the instance ID and model name. Use this snippet inside the `/fact` handler.

```python
chat_providers = await models.list_providers(kind=ProviderKind.CHAT)
tts_provider = await models.current_provider(kind=ProviderKind.TEXT_TO_SPEECH, umo=event.umo)
stt_provider = await models.current_provider(kind=ProviderKind.SPEECH_TO_TEXT, umo=event.umo)
```

Use `ProviderKind.EMBEDDING`, `ProviderKind.RERANK`, and `ProviderKind.DECISION` to list embedding, reranking, and decision providers.

### Read a stream

Replace the lines starting at `reply =` in the `/fact` handler, keeping the method indentation. First `await` the stream, then use `async for` to read text increments. This example combines them into one reply.

```python
stream = await models.chat(
    input=f"Give me one fun fact about {topic}.",
    provider_id=provider.id,
    streaming=True,
)
parts: list[str] = []
async for chunk in stream:
    parts.append(chunk.delta)
return "".join(parts) or "The model returned no text."
```

If the loop may exit early with `break` or `return`, import `aclosing` from `contextlib` and wrap the loop in `async with aclosing(stream):` to close the stream promptly.

<!--@include: ../../../_shared/ai/models.md#decision-->

Request the decision capability in `metadata.yaml`.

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
            question="Is this text a question?",
            state=text,
            threshold=0.7,
        )
        return "Yes" if is_question else "No"
```

<!--@include: ../../../_shared/ai/models.md#questions-->

Import the question types from `astrbot_plugin.decision`. SDK decision calls accept text and JSON data. Use this snippet inside an async method.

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

Use `ask()` to check whether the user needs help and pick a response style in one request. Read each answer by its key.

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

## Other model calls {#other-models}

Here `models` means `self.context.models`. Configure the corresponding provider in the WebUI and [request the capability](../plugin-metadata.md#capabilities). Await each call. Pass `provider_id` to select a specific instance.

| Task | Call | Result | Capability |
| --- | --- | --- | --- |
| Embed text | `models.embed(input=("tea", "coffee"))` | `result.embeddings` contains vectors in input order | `models.embed` |
| Rerank documents | `models.rerank(query="tea", documents=["tea", "coffee"], top_n=1)` | `result[0].index` is the original document index and `.score` is the relevance score | `models.rerank` |
| Transcribe audio | `models.transcribe(audio=audio)` with an audio asset reference or public URL | `result.text` | `models.transcribe` |
| Synthesize speech | `models.synthesize(text="Hello!")` | An audio asset reference | `models.synthesize` |
