# Models

Use `self.context.models` to inspect providers, generate a response, or make a structured decision. Try the examples separately using the [glossary plugin](../ai.md) directory and its `main:Main` entry point.

## Chat models {#chat-models}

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


class Main(Star):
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

- `current_provider()` and `list_providers(kind=ProviderKind.CHAT)` return public provider metadata. Both use the default `models.inspect` grant. Pass the instance ID `provider.id` to select a provider.
- In a message handler, omit `provider_id` to let AstrBot choose the provider for the session. Pass a tuple of previous messages in `messages` for context. Use an [agent](./agent.md) to reuse conversation history and execute tools automatically.
- When you pass registered tool names to `chat()`, your plugin handles any calls the model requests in `reply.tool_calls`.

### Read a stream

Replace the lines starting at `reply =` in the method above, keeping the method indentation. First `await` the stream, then use `async for` to read text increments. This example combines them into one reply.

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

## Decision models {#decision-models}

Configure a decision model and request the decision capability in `metadata.yaml`.

```yaml
capabilities:
  required:
    - id: models.decision
```

Replace `main.py` with the code below, reload the plugin, and send `/isquestion Why?`. The method `yes_no()` returns `True` when the probability of a positive answer reaches the threshold.

```python
from astrbot_plugin import Star, on


class Main(Star):
    @on.command("isquestion")
    async def classify(self, text: str) -> str:
        is_question = await self.context.models.decision.yes_no(
            question="Is this text a question?",
            state=text,
            threshold=0.7,
        )
        return "Yes" if is_question else "No"
```

For multiple choices, call `choose()` and read `.choice` on the result. To ask several questions about the same material, use `ask()`.

See [models](https://astrbotdevs.github.io/astrbot-plugin-sdk/ref/models/) and [decisions](https://astrbotdevs.github.io/astrbot-plugin-sdk/ref/decisions/) for signatures and more examples.
