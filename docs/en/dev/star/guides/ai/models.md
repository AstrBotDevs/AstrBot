# Models

Call a model to generate a reply or make a structured decision. For tool execution or conversation history, see [Agents](./agent.md).

## Chat Models (`>= v4.5.7`) {#chat-models}

### Getting the Chat Model ID & Generating a Reply

```py
from astrbot.core.exceptions import ProviderNotFoundError

umo = event.unified_msg_origin
try:
    provider_id = await self.context.get_current_chat_provider_id(umo=umo)
    llm_resp = await self.context.llm_generate(
        chat_provider_id=provider_id,  # Chat model ID
        system_prompt="Be concise.",
        prompt="Hello, world!",
        # Also supports image_urls, audio_urls, contexts, tools, and forwarded kwargs like temperature/max_tokens
        temperature=0.2,
    )
    reply_text = llm_resp.completion_text or ""
except ProviderNotFoundError:
    self.logger.warning("No chat provider configured for this session")
```

> [!WARNING]
> **Cold-Boot Timing & Errors**:
> - During cold boot, `Star.__init__()` and `Star.initialize()` run **before** `ProviderManager` initializes, so provider lookups return empty lists there. Look up providers inside `@filter.on_astrbot_loaded()` or runtime handlers instead.
> - `get_current_chat_provider_id()`, `llm_generate()`, and `tool_loop_agent()` raise `ProviderNotFoundError` (`from astrbot.core.exceptions import ProviderNotFoundError`) when no matching provider is configured.
> - Passing `tools=tool_set` to `llm_generate()` returns tool call requests without executing them automatically; inspect the parallel lists `llm_resp.tools_call_name`, `llm_resp.tools_call_args`, and `llm_resp.tools_call_ids`.

### Direct Streaming via `Provider.text_chat_stream()`

When calling `Provider.text_chat()` or `text_chat_stream()` directly, the tool parameter is **`func_tool=`** (not `tools=`). `text_chat_stream()` yields incremental chunks with `is_chunk=True` followed by **one final accumulated `LLMResponse` with `is_chunk=False`**. Always read `resp.completion_text` immediately on each chunk rather than storing `resp` references (some providers mutate the same `LLMResponse` object in place):

```python
prov = await self.context.get_using_provider_async(umo=event.unified_msg_origin)
if prov:
    models = await prov.get_models()  # list[str]
    deltas: list[str] = []
    final_resp = None
    async for resp in prov.text_chat_stream(prompt="Hello", func_tool=None):
        if resp.is_chunk:
            if resp.completion_text:  # may be None on reasoning-only chunks
                deltas.append(resp.completion_text)
        else:
            final_resp = resp  # full accumulated text, tools_call_*, and usage
```

## Decision Models (`>= v4.29.4`) {#decision-models}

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

To answer multiple questions in one request, call `ask({name: question}, state=...)`. Answers use the same keys. Import these types from `astrbot.api.provider`:

| Question type | Configuration | Answer type and main fields |
| --- | --- | --- |
| `DecisionBooleanQuestion` | `instructions`: a statement to evaluate; optional `criteria` (keys must be a subset of `{"true", "false"}`). | `DecisionBooleanAnswer.probability`: probability that the statement is true (`0.0`–`1.0`). |
| `DecisionChoiceQuestion` | `instructions` and `criteria`: `Mapping[str, str]` mapping option IDs to descriptions (`>= 2` items). | `DecisionChoiceAnswer`: `choice`, `probability`, `probabilities`, `confidence`. |
| `DecisionScoreQuestion` | `instructions` and `criteria`: **must be a `list[str]`** (not a `tuple`) of 2–10 non-empty ordered level descriptions. | `DecisionScoreAnswer`: `score`, `legend`, `probabilities`, `confidence` (`legend`/`probabilities` keys are stringified indices `"0"`, `"1"`, ...). |

```python
from astrbot.api.provider import (
    DecisionBooleanAnswer,
    DecisionBooleanQuestion,
    DecisionChoiceAnswer,
    DecisionChoiceQuestion,
    DecisionError,
    DecisionScoreAnswer,
    DecisionScoreQuestion,
)

try:
    answers = await self.context.decision.ask(
        {
            "urgent": DecisionBooleanQuestion(
                instructions="Is this request urgent?",
                criteria={"true": "Needs immediate action", "false": "Can wait"},
            ),
            "route": DecisionChoiceQuestion(
                instructions="Select support queue.",
                criteria={"billing": "Payment issues", "tech": "Technical bugs"},
            ),
            "severity": DecisionScoreQuestion(
                instructions="Rate issue severity.",
                criteria=["Low", "Medium", "High"],  # must be list[str]
            ),
        },
        state={"text": "Production checkout returns 500 for all users."},
    )
    urgent_ans: DecisionBooleanAnswer = answers["urgent"]
    route_ans: DecisionChoiceAnswer = answers["route"]
    sev_ans: DecisionScoreAnswer = answers["severity"]  # sev_ans.probabilities["2"]
except DecisionError as e:
    self.logger.warning("Decision provider unavailable: %s", e)
```

An unavailable provider, failed request, or invalid response raises `DecisionError`. Pass `default=False` to `yes_no()` to return a fallback value on `DecisionError` (note that invalid arguments such as out-of-range `threshold` or non-JSON-serializable `state` raise `ValueError`, which `default` does not catch).

## TTS, STT, Embedding, Rerank & Provider Lookup {#other-providers}

To invoke TTS, STT, Embedding, or Rerank providers directly, use the **async** `Context` lookup methods (`>= v4.27.3`):

```python
import asyncio

umo = event.unified_msg_origin

# Get active Chat / TTS / STT providers for this session (>= v4.27.3).
# Note: get_using_{tts,stt}_provider_async returns None when the WebUI auto-TTS/STT toggle is off;
# fall back to get_all_{tts,stt}_providers() or get_provider_by_id() for on-demand synthesis/transcription.
chat_provider = await self.context.get_using_provider_async(umo=umo)
tts_providers = self.context.get_all_tts_providers()
tts_provider = await self.context.get_using_tts_provider_async(umo=umo) or (
    tts_providers[0] if tts_providers else None
)
stt_providers = self.context.get_all_stt_providers()
stt_provider = await self.context.get_using_stt_provider_async(umo=umo) or (
    stt_providers[0] if stt_providers else None
)

# TTS: returns an audio file path
if tts_provider:
    audio_path = await tts_provider.get_audio("Hello, world!")

    # Streaming TTS (check tts_provider.support_stream(); push None to text_q as EOF sentinel)
    text_q: asyncio.Queue[str | None] = asyncio.Queue()
    audio_q: asyncio.Queue[bytes | tuple[str, bytes] | None] = asyncio.Queue()
    worker = asyncio.create_task(tts_provider.get_audio_stream(text_q, audio_q))
    await text_q.put("First sentence.")
    await text_q.put(None)
    while (item := await audio_q.get()) is not None:
        wav_bytes = item[1] if isinstance(item, tuple) else item
    await worker

# STT: accepts a local audio path or URL and returns transcribed text
if stt_provider:
    text = await stt_provider.get_text("path/to/audio.wav")

# Look up any provider by ID (LLM / TTS / STT / Embedding / Rerank / Decision)
provider = self.context.get_provider_by_id("your_provider_id")

# Embedding providers (>= v3.5.23)
embedding_providers = self.context.get_all_embedding_providers()
if embedding_providers:
    ep = embedding_providers[0]
    vector = await ep.get_embedding("AstrBot")
    vecs = await ep.get_embeddings(text=["hello", "world"])  # singular `text` parameter

    async def on_progress(done: int, total: int) -> None:  # must be async def
        self.logger.info("embedding progress: %d/%d", done, total)

    batch_vecs = await ep.get_embeddings_batch(
        texts=["a", "b", "c"], batch_size=16, progress_callback=on_progress
    )

# Rerank providers (get_all_rerank_providers >= v4.30.4)
# RerankResult lives in astrbot.core.provider.entities with index: int (0-based) and relevance_score: float
rerank_providers = self.context.get_all_rerank_providers()
if rerank_providers:
    docs = ["Python guide", "Weather forecast", "AstrBot plugin development"]
    results = await rerank_providers[0].rerank(query="AstrBot plugin", documents=docs, top_n=2)
    ranked = [(docs[r.index], r.relevance_score) for r in results]
```

> [!WARNING]
> The synchronous methods `get_using_provider()`, `get_using_tts_provider()`, and `get_using_stt_provider()` are `@deprecated` since `v4.27.3`. Always use the `*_async()` variants in new plugins.

## Registering a Custom Provider Adapter {#custom-provider-adapter}

To integrate a custom model backend (corresponding to `category: provider_adapter` in `metadata.yaml`), register the adapter class at module import time with `@register_provider_adapter` (`astrbot.core.provider.register`) and clean up the registry in `Star.terminate()` for safe hot-reloads:

```python
from astrbot.api.provider import LLMResponse, Provider, ProviderType
from astrbot.api.star import Context, Star
from astrbot.core.provider.register import (
    provider_cls_map,
    provider_registry,
    register_provider_adapter,
)

PROVIDER_TYPE = "my_custom_llm"

if PROVIDER_TYPE not in provider_cls_map:
    @register_provider_adapter(
        PROVIDER_TYPE,
        "My custom chat provider",
        provider_type=ProviderType.CHAT_COMPLETION,
        default_config_tmpl={
            # REQUIRED so the WebUI template selector lists this provider adapter
            "provider_type": ProviderType.CHAT_COMPLETION.value,
            "api_base": "https://api.example.com/v1",
            "key": [],
            "model": "my-model-1",
        },
    )
    class MyCustomProvider(Provider):
        def __init__(self, provider_config: dict, provider_settings: dict) -> None:
            super().__init__(provider_config, provider_settings)
            self._key = (self.get_keys() or [""])[0]
            self.set_model(provider_config.get("model", "my-model-1"))

        def get_current_key(self) -> str:
            return self._key

        def set_key(self, key: str) -> None:
            self._key = key

        async def get_models(self) -> list[str]:
            return [self.get_model()]

        async def text_chat(self, prompt=None, **kwargs) -> LLMResponse:
            return LLMResponse(role="assistant", completion_text=f"Echo: {prompt}")

        async def terminate(self) -> None:
            pass


class MyProviderPlugin(Star):
    def __init__(self, context: Context):
        super().__init__(context)

    async def terminate(self) -> None:
        pm = provider_cls_map.pop(PROVIDER_TYPE, None)
        if pm in provider_registry:
            provider_registry.remove(pm)
```

> [!NOTE]
> - The constructor signature is always `(self, provider_config: dict, provider_settings: dict)`. Providers may also define optional async `initialize()` and `terminate()` hooks.
> - Base classes for custom TTS, Embedding, and Rerank providers live in `astrbot.core.provider.provider` (`TTSProvider`, `EmbeddingProvider`, `RerankProvider`).
> - `context.register_provider(provider)` appends to `provider_insts` without updating `inst_map`, so `get_provider_by_id()` and `llm_generate()` will not find it; always register custom backends via `@register_provider_adapter`.


