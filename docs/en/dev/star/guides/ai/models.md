# Models

Call a model to generate a reply or make a structured decision. For tool execution or conversation history, see [Agents](./agent.md).

## Chat Models {#chat-models}

### Getting the Chat Model ID for the Current Session

```py
umo = event.unified_msg_origin
provider_id = await self.context.get_current_chat_provider_id(umo=umo)
```

### Getting the Provider Instance for the Current Session

When you need the active chat, TTS, or STT provider instance for a session, use the async methods (the synchronous `get_using_provider()`, `get_using_tts_provider()`, and `get_using_stt_provider()` methods are deprecated):

```py
chat_provider = await self.context.get_using_provider_async(umo=umo)
tts_provider = await self.context.get_using_tts_provider_async(umo=umo)
stt_provider = await self.context.get_using_stt_provider_async(umo=umo)
```

### Getting Provider Instances by ID or Type

To look up a configured provider instance by ID (covering chat, TTS, STT, embedding, rerank, and decision providers) or list all configured instances of a given type, use:

```py
provider = self.context.get_provider_by_id("my_provider_id")

chat_providers = self.context.get_all_providers()
tts_providers = self.context.get_all_tts_providers()
stt_providers = self.context.get_all_stt_providers()
embedding_providers = self.context.get_all_embedding_providers()
rerank_providers = self.context.get_all_rerank_providers()
```

### Generate a reply

```py
llm_resp = await self.context.llm_generate(
    chat_provider_id=provider_id,  # Chat model ID
    prompt="Hello, world!",
)
# print(llm_resp.completion_text) # Get the returned text
```

## Decision Models {#decision-models}

Use a decision provider to decide whether to reply or which action to take. Configure one under **Providers → Decision** in the WebUI, then call `self.context.decision`.

```py
should_reply = await self.context.decision.yes_no(
    question="Should the assistant reply to this message?",
    state="I cannot log in; every request returns 500.",
    threshold=0.7,
)

strategy = await self.context.decision.choose(
    question="Which reply strategy should be used?",
    criteria={"short": "A brief reply", "detailed": "A detailed reply"},
    state="The user asks for step-by-step troubleshooting.",
)
print(strategy.choice)
```

`yes_no()` returns a `bool`: `True` when the affirmative probability meets `threshold`. `choose()` returns a `DecisionChoiceAnswer`; read `.choice` for the selected value.

`state` supplies context as text, a list, or a dict. Calls use the current decision provider unless you pass `provider_id`.

The System One decision provider accepts `probabilities` only when their sum is within the option-count rounding error of `1.0`. For providers that do not normalize probabilities strictly, set the optional `probability_sum_tolerance` (range `(0, 0.1]`) in the provider configuration; it only relaxes validation and does not rewrite the returned raw probabilities.

To answer multiple questions in one request, call `ask({name: question}, state=...)`. Answers use the same keys. Import these types from `astrbot.api.provider`:

| Question type | Configuration | Answer type and main field |
| --- | --- | --- |
| `DecisionBooleanQuestion` | `instructions`: a statement to evaluate. | `DecisionBooleanAnswer.probability`: probability that the statement is true. |
| `DecisionChoiceQuestion` | `instructions` and `criteria`: option IDs mapped to descriptions. | `DecisionChoiceAnswer.choice`: the selected option ID. |
| `DecisionScoreQuestion` | `instructions` and `criteria`: 2–10 level descriptions, lowest to highest. | `DecisionScoreAnswer.score`: a possibly fractional rating from 0 to the number of levels minus 1. |

An unavailable provider, failed request, or invalid response raises `DecisionError`. Pass `default=False` to `yes_no()` to return a fallback value for these errors.

