# 模型

直接调用模型生成回复或进行结构化判断。需要执行工具或沿用会话历史时，参见 [Agent](./agent.md)。

## 对话模型（`>= v4.5.7`） {#chat-models}

### 获取当前会话使用的聊天模型 ID 与生成回复

```py
from astrbot.core.exceptions import ProviderNotFoundError

umo = event.unified_msg_origin
try:
    provider_id = await self.context.get_current_chat_provider_id(umo=umo)
    llm_resp = await self.context.llm_generate(
        chat_provider_id=provider_id,  # 聊天模型 ID
        system_prompt="请用一句话回答。",
        prompt="Hello, world!",
        # 还支持 image_urls、audio_urls、contexts、tools 以及透传的 OpenAI 兼容参数如 temperature/max_tokens
        temperature=0.2,
    )
    reply_text = llm_resp.completion_text or ""
except ProviderNotFoundError:
    self.logger.warning("当前会话未配置聊天模型提供商")
```

> [!WARNING]
> **冷启动时机与异常处理**：
> - 冷启动阶段 `Star.__init__()` 与 `Star.initialize()` 会**早于** `ProviderManager` 初始化，因此在启动期直接查询模型会拿到空列表。请在 `@filter.on_astrbot_loaded()` 或运行时消息处理器中获取 Provider。
> - `get_current_chat_provider_id()`、`llm_generate()` 与 `tool_loop_agent()` 在未配置或找不到对应 Provider 时都会抛出 `ProviderNotFoundError`（位于 `astrbot.core.exceptions`）。
> - 向 `llm_generate(tools=tool_set)` 传入工具时，不会自动执行工具循环；可从 `llm_resp.tools_call_name`、`llm_resp.tools_call_args`、`llm_resp.tools_call_ids`（等长并行列表）读取模型请求的工具调用。

### 直接调用 `Provider.text_chat_stream()` 获取流式输出

底层直调 `Provider.text_chat()` 或 `text_chat_stream()` 时，工具参数名为 **`func_tool=`**（不是 `tools=`）。`text_chat_stream()` 会先产出多条 `is_chunk=True` 的增量响应，最后再产出**一条 `is_chunk=False` 的完整汇总响应**；务必在每次增量迭代时立即提取文本，切勿直接拼接全部响应或缓存 `resp` 引用（部分 Provider 会原地复用同一个 `LLMResponse` 实例）：

```python
prov = await self.context.get_using_provider_async(umo=event.unified_msg_origin)
if prov:
    models = await prov.get_models()  # list[str]
    deltas: list[str] = []
    final_resp = None
    async for resp in prov.text_chat_stream(prompt="Hello", func_tool=None):
        if resp.is_chunk:
            if resp.completion_text:  # completion_text 在纯思考块上可能为 None
                deltas.append(resp.completion_text)
        else:
            final_resp = resp  # 完整累计文本、tools_call_* 与 usage
```

## 判断模型（`>= v4.29.4`） {#decision-models}

判断提供商用于是否回复、选择执行分支等任务。先在 WebUI **模型提供商 → 判断** 中配置提供商，再通过 `self.context.decision` 调用。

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

`yes_no()` 返回 `bool`，当肯定概率达到 `threshold` 时为 `True`；`choose()` 返回 `DecisionChoiceAnswer`，通过 `.choice` 读取选项值。

`state` 提供判断所需的上下文，支持文本、列表或字典。默认使用当前判断提供商，也可传入 `provider_id` 指定。

需要一次回答多个问题时，调用 `ask({问题名: 问题对象}, state=...)`，结果按问题名返回。以下类型从 `astrbot.api.provider` 导入：

| 问题类型 | 配置 | 返回类型及主要字段 |
| --- | --- | --- |
| `DecisionBooleanQuestion` | `instructions`：待判断的陈述；可选 `criteria`（键仅允许 `{"true", "false"}` 子集）。 | `DecisionBooleanAnswer.probability`：陈述为真的概率（`0.0`～`1.0`）。 |
| `DecisionChoiceQuestion` | `instructions` 和 `criteria`：选项 ID 到描述的 `Mapping[str, str]`（至少 2 项）。 | `DecisionChoiceAnswer`：含 `choice`、`probability`、`probabilities`、`confidence`。 |
| `DecisionScoreQuestion` | `instructions` 和 `criteria`：**必须是 `list[str]`**（不可传 `tuple`），含 2～10 个由低到高的非空等级描述。 | `DecisionScoreAnswer`：含 `score`、`legend`、`probabilities`、`confidence`（`legend`/`probabilities` 的键为字符串索引 `"0"`, `"1"`, ...）。 |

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
                criteria=["Low", "Medium", "High"],  # 必须为 list[str]
            ),
        },
        state={"text": "Production checkout returns 500 for all users."},
    )
    urgent_ans: DecisionBooleanAnswer = answers["urgent"]
    route_ans: DecisionChoiceAnswer = answers["route"]
    sev_ans: DecisionScoreAnswer = answers["severity"]  # sev_ans.probabilities["2"]
except DecisionError as e:
    self.logger.warning("判断模型不可用: %s", e)
```

提供商不可用、请求失败或返回结果无效时抛出 `DecisionError`。`yes_no()` 可通过 `default=False` 在发生 `DecisionError` 时返回默认值（注意参数校验失败如 `threshold` 越界或 `state` 不可 JSON 序列化会抛出 `ValueError`，不会被 `default` 捕获）。

## TTS / STT / Embedding / Rerank 与获取 Provider 实例 {#other-providers}

需要直接调用语音合成（TTS）、语音识别（STT）、向量化（Embedding）、重排（Rerank）或按 ID 获取提供商实例时，请使用 `Context` 提供的**异步**获取方法（`>= v4.27.3`）：

```python
import asyncio

umo = event.unified_msg_origin

# 获取当前会话的聊天 / TTS / STT 提供商（>= v4.27.3，推荐异步接口）
# 注意：若 WebUI 未开启自动语音回复/转文本开关，get_using_{tts,stt}_provider_async 会返回 None，
# 按需主动调用时可回退至 get_all_{tts,stt}_providers() 或 get_provider_by_id()。
chat_provider = await self.context.get_using_provider_async(umo=umo)
tts_providers = self.context.get_all_tts_providers()
tts_provider = await self.context.get_using_tts_provider_async(umo=umo) or (
    tts_providers[0] if tts_providers else None
)
stt_providers = self.context.get_all_stt_providers()
stt_provider = await self.context.get_using_stt_provider_async(umo=umo) or (
    stt_providers[0] if stt_providers else None
)

# 调用 TTS（返回音频文件路径）
if tts_provider:
    audio_path = await tts_provider.get_audio("你好，世界！")

    # 流式 TTS（检查 tts_provider.support_stream()，向 text_q 放入 None 表示输入结束）
    text_q: asyncio.Queue[str | None] = asyncio.Queue()
    audio_q: asyncio.Queue[bytes | tuple[str, bytes] | None] = asyncio.Queue()
    worker = asyncio.create_task(tts_provider.get_audio_stream(text_q, audio_q))
    await text_q.put("第一句。")
    await text_q.put(None)
    while (item := await audio_q.get()) is not None:
        wav_bytes = item[1] if isinstance(item, tuple) else item
    await worker

# 调用 STT（传入本地音频路径或 URL，返回识别文本）
if stt_provider:
    text = await stt_provider.get_text("path/to/audio.wav")

# 按 ID 获取任意类型提供商（LLM / TTS / STT / Embedding / Rerank / Decision）
provider = self.context.get_provider_by_id("your_provider_id")

# Embedding 向量化（>= v3.5.23）
embedding_providers = self.context.get_all_embedding_providers()
if embedding_providers:
    ep = embedding_providers[0]
    vector = await ep.get_embedding("AstrBot")
    vecs = await ep.get_embeddings(text=["hello", "world"])  # 参数名为单数 text

    async def on_progress(done: int, total: int) -> None:  # 必须是 async 函数
        self.logger.info("embedding progress: %d/%d", done, total)

    batch_vecs = await ep.get_embeddings_batch(
        texts=["a", "b", "c"], batch_size=16, progress_callback=on_progress
    )

# Rerank 文档重排（get_all_rerank_providers >= v4.30.4）
# RerankResult 位于 astrbot.core.provider.entities，含 index: int（0 基下标）与 relevance_score: float
rerank_providers = self.context.get_all_rerank_providers()
if rerank_providers:
    docs = ["Python 教程", "天气预报", "AstrBot 插件开发"]
    results = await rerank_providers[0].rerank(query="AstrBot 插件", documents=docs, top_n=2)
    ranked = [(docs[r.index], r.relevance_score) for r in results]
```

> [!WARNING]
> 同步方法 `get_using_provider()`、`get_using_tts_provider()`、`get_using_stt_provider()` 自 `v4.27.3` 起已标记 `@deprecated`，新插件请一律使用对应的 `*_async()` 版本。

## 注册自定义模型提供商适配器 {#custom-provider-adapter}

若插件需要接入新的模型服务（对应 `metadata.yaml` 中 `category: provider_adapter`），使用 `@register_provider_adapter`（位于 `astrbot.core.provider.register`）在模块导入阶段注册，并在 `Star.terminate()` 中清理注册表以支持热重载：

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
        "我的自定义聊天模型提供商",
        provider_type=ProviderType.CHAT_COMPLETION,
        default_config_tmpl={
            # 必须显式包含 provider_type，否则 WebUI 模板列表不会显示该适配器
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
> - 构造函数签名固定为 `(self, provider_config: dict, provider_settings: dict)`，可按需实现可选异步生命周期钩子 `async def initialize(self)` 与 `async def terminate(self)`。
> - 若需要自定义 TTS / Embedding / Rerank 提供商，基类需从 `astrbot.core.provider.provider` 导入（`TTSProvider` / `EmbeddingProvider` / `RerankProvider`）。
> - `context.register_provider(provider)` 仅追加到 `provider_insts` 而不更新 `inst_map`，无法通过 `get_provider_by_id()` 或 `llm_generate()` 查找到；正式接入模型提供商请始终使用 `@register_provider_adapter`。


