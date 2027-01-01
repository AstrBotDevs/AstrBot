# 模型

<!--@include: ../../../_shared/ai/models.md#intro-->

将以下内容放在 `main.py`，重载后发送 `/fact 月球`。示例先查询当前会话选中的提供商，以便在没有配置时提示用户。

```python
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Star


class GlossaryPlugin(Star):
    @filter.command("fact")
    async def fact(self, event: AstrMessageEvent, topic: str):
        provider = await self.context.get_using_provider_async(
            umo=event.unified_msg_origin
        )
        if provider is None:
            yield event.plain_result("请先配置聊天模型。")
            return

        reply = await self.context.llm_generate(
            chat_provider_id=provider.meta().id,
            prompt=f"分享一条关于 {topic} 的冷知识。",
        )
        yield event.plain_result(reply.completion_text or "模型没有返回文本。")
```

### 查询模型提供商 {#providers}

#### 获取当前会话使用的聊天模型 ID

```py
umo = event.unified_msg_origin
provider_id = await self.context.get_current_chat_provider_id(umo=umo)
```

#### 获取当前会话使用的模型提供商实例

如需直接获取当前会话的对话、TTS 或 STT 提供商实例，请使用异步方法（同步方法 `get_using_provider()`、`get_using_tts_provider()`、`get_using_stt_provider()` 均已标记为弃用）：

```py
chat_provider = await self.context.get_using_provider_async(umo=umo)
tts_provider = await self.context.get_using_tts_provider_async(umo=umo)
stt_provider = await self.context.get_using_stt_provider_async(umo=umo)
```

#### 按 ID 或类型获取模型提供商实例

如需根据配置中的提供商 ID 获取对应实例（支持对话、TTS、STT、嵌入、重排序和判断提供商），或列出某类已配置的全部提供商实例，可调用以下方法：

```py
provider = self.context.get_provider_by_id("my_provider_id")

chat_providers = self.context.get_all_providers()
tts_providers = self.context.get_all_tts_providers()
stt_providers = self.context.get_all_stt_providers()
embedding_providers = self.context.get_all_embedding_providers()
rerank_providers = self.context.get_all_rerank_providers()
```

### 生成回复

```py
llm_resp = await self.context.llm_generate(
    chat_provider_id=provider_id,  # 聊天模型 ID
    prompt="Hello, world!",
)
# print(llm_resp.completion_text) # 获取返回的文本
```

<!--@include: ../../../_shared/ai/models.md#decision-->

```python
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Star


class GlossaryPlugin(Star):
    @filter.command("isquestion")
    async def classify(self, event: AstrMessageEvent, text: str):
        is_question = await self.context.decision.yes_no(
            question="这段文字是在提问吗？",
            state=text,
            threshold=0.7,
        )
        yield event.plain_result("是" if is_question else "否")
```

<!--@include: ../../../_shared/ai/models.md#questions-->

从 `astrbot.api.provider` 导入表中的问题类型。以下片段在插件的异步方法中运行。

```py
should_reply = await self.context.decision.yes_no(
    question="Should the assistant reply to this message?",
    state="I cannot log in. Every request returns 500.",
    threshold=0.7,
)

strategy = await self.context.decision.choose(
    question="Which reply strategy should be used?",
    criteria={"short": "A brief reply", "detailed": "A detailed reply"},
    state="The user asks for step-by-step troubleshooting.",
)
print(strategy.choice)
```

### 在 OpenAI Decisions 中使用图片

在 WebUI「模型提供商」→「判断」中新增「OpenAI Decisions」模板，配置 API Key、接口基础地址（默认为 `https://api.openai.com/v1`）和模型。调用判断服务时指定 `provider_id="openai_decision"`。

`DecisionInput` 作为一条 user 消息发送，文本块转为 `input_text`，图片转为 `input_image`，保持原有顺序。普通文本和业务 JSON 的处理方式不变。

#### 显式图片输入

共享 `state` 可以使用 `DecisionInput` 让文本与多张图片交错排列，用法与下方 Gemini 示例相同，只需传入 `provider_id="openai_decision"`。OpenAI 不会在相邻文本块之间插入分隔符，请自行添加空格或换行。

```py
from astrbot.api.provider import DecisionBooleanQuestion, DecisionInput, DecisionMedia

state = DecisionInput(content=[
    "Reference:\n",
    DecisionMedia(type="image", mime_type="image/png", uri="https://example.com/ref.png"),
    "\nCandidate:\n",
    DecisionMedia(type="image", mime_type="image/jpeg", data=jpeg_base64),
])
```

- 仅支持 `type="image"`，`mime_type` 须为图片的实际 `image/*` 类型，其他媒体类型会被拒绝。官方 Decisions 文档未列出支持的图片格式，具体格式由 OpenAI 服务端校验。
- `uri` 和 `data` 必须且只能提供一个。`uri` 需为可公开访问的 HTTP(S) 图片地址；`data` 为不带前缀的 Base64，适配器会按 `mime_type` 组装成 `data:` URL。不支持 `file_id`、本地路径和 `data:` 形式的 `uri`。
- 不支持 `resolution`：传入任何值都会抛出 `ValueError`，不会映射为 OpenAI 的 `detail`。图片 `detail` 使用接口默认值 `auto`。
- 组装后的单个图片 URL 不超过 1 GiB（接口 schema 上限）。官方 Decisions 文档未单独列出图片大小与数量限制，可访问性、总请求大小与图片数量由 OpenAI 服务端校验。

三种问题的 `instructions` 也可以传入 `DecisionInput`，为每个问题单独提供图片，例如共享参考图放在 `state`，每题放不同的候选图。转换与校验规则同上，问题中的图片与 `state` 中的图片共享请求的图片额度。纯文本 `instructions` 仍可直接传字符串；`yes_no()` 和 `choose()` 只接受文本问题，需要图片时请使用 `ask()`。

```py
answers = await self.context.decision.ask(
    {
        "match_a": DecisionBooleanQuestion(DecisionInput(content=[
            "Does this candidate match the reference?\n",
            DecisionMedia(type="image", mime_type="image/png", uri="https://example.com/a.png"),
        ])),
    },
    state=DecisionInput(content=["Reference:\n", reference_image]),
    provider_id="openai_decision",
)
```

不支持消息/工具调用历史、提示缓存控制与 `safety_identifier`。模型对任一问题拒答（`refusal`）时，整批 `ask()` 抛出 `DecisionError`，不会当作否定、零分或空结果；`yes_no(default=...)` 的降级行为保持不变。

### 使用 Gemini Decisions

在 WebUI「模型提供商」→「判断」中新增「Gemini Decisions」模板。填写 Gemini API Key（支持 `$ENV_NAME` 环境变量引用），接口基础地址默认为 `https://generativelanguage.googleapis.com/v1beta`，默认模型为 `gemini-decision-2`。AstrBot 会自动补全 `/decisions`（路径已以它结尾时不重复追加），通过 `x-goog-api-key` 请求头发送密钥。保存后使用提供商的连接测试检查访问权限。你的 Google API 项目需要具有该模型的访问权限与可用额度，添加配置本身不会开通它们。

适配器直接调用 REST 接口，无需升级 Google SDK。超时、总超时（包含排队与重试）、最大并发、代理和自定义请求头与 OpenAI Decisions 使用同一套约定。处理大媒体时，请按需调高 `timeout`（默认 5 秒）和 `total_timeout`（默认 10 秒）。它只在插件显式调用判断服务时运行，不会自动参与主对话流程。

使用上文通用的 `ask()`、`choose()` 和 `yes_no()` 方法，并指定 `provider_id="gemini_decision"`。

Gemini 布尔题使用 `noul`，表示**为真**的概率。`yes_no()` 将此概率与阈值比较。适配器尚未暴露可选布尔判定描述 `true_description` 和 `false_description`，可将相应定义写入 `instructions`。

Gemini Decision 1 的 `noul` 范围为 `[0.01, 0.99]`，Gemini Decision 2 扩展到 `[0, 1]`。Decision 2 的 `score` 置信度会考虑预测结果在评分附近的集中程度。如需获取各档概率的最大值，请使用 `max(answer.probabilities.values())`。[切换模型](https://aistudio.google.com/docs/decisions-api#calibration-migration)时，请使用实际业务中的标注样本，按题型重新校准阈值。

每次请求支持 1–1,000 道题，每道单选支持 2–255 个选项，评分支持 2–255 档（推荐 2–10 档）。选项 ID 须为非空字符串，描述可以为空。非法输入会在发送前抛出 `ValueError`，其余接口约束由 Google 服务端校验。调用方的问题 ID 在内部映射，返回答案仍保留原始键。

答案缺失或不一致会让整批调用抛出 `DecisionError`。[官方接口](https://aistudio.google.com/docs/decisions-api)通过 HTTP 400 返回安全拦截，`error.code` 为 `safety`、`prohibited_content`、`blocklist`、`image_safety` 或 `content_blocked`。HTTP 400 错误包含已识别的 `invalid_request` 分类（若存在），不会输出未知错误码或服务器消息；拦截不会被转换成答案。`yes_no(default=...)` 保留显式降级行为。

Gemini 将普通字典和列表（包括空容器）发送为 JSON 文本。省略 `state`、传入 `None` 或空字符串时，使用 JSON 文本 `"{}"`，因为接口不接受空输入。不支持或无法序列化的值以及 `NaN`/`Infinity` 会被拒绝。通过下方的 `DecisionInput` 显式传入媒体；问题指令仍只支持文本。

#### 显式多模态输入

从 `astrbot.api.provider` 导入 `DecisionInput` 和 `DecisionMedia`。`DecisionInput.content` 是非空的有序列表，成员为文本字符串或 `DecisionMedia` 对象。Gemini 拼接相邻文本块时不会自动插入分隔符，请自行添加空格或换行。

```py
from astrbot.api.provider import DecisionInput, DecisionMedia

photo = DecisionInput(content=[
    "Inspect this product photo.\n",
    DecisionMedia(
        type="image",
        uri="https://example.com/product.png",  # Replace with an accessible media URL.
        mime_type="image/png",
        resolution="low",
    ),
])

has_damage = await self.context.decision.yes_no(
    "Does the product have visible damage?",
    state=photo,
    provider_id="gemini_decision",
)
```

同一个 `state` 也可用于 `ask()` 和 `choose()`。每个 `DecisionMedia` 必须指定真实的 `mime_type`，并且只提供 `uri` 或 `data` 中的一项。内联媒体使用 `data=base64.b64encode(file_bytes).decode("ascii")`，不加 data URI 前缀。适配器按编码长度估算内联媒体大小（每次请求合计不超过 100 MB，每个 PDF 不超过 50 MB），不会为校验而在内存中完整解码载荷。适配器不会自动读取本地路径或上传文件。

| `type` | MIME 类型示例 | 输入方式 |
| --- | --- | --- |
| `image` | `image/png`、`image/jpeg` | base64 `data` 或 HTTPS `uri` |
| `audio` | `audio/wav`、`audio/mp3` | base64 `data` 或 HTTPS `uri` |
| `video` | `video/mp4` | base64 `data` 或 HTTPS `uri` |
| `document` | `application/pdf` | base64 `data` 或 HTTPS `uri` |

Gemini 接受公开或签名 HTTPS URL（每个外部 URL 最多 15 MB），以及 Files API 返回的 HTTPS URI；视频还支持公开的 YouTube 链接。不支持直接使用 `gs://` URI。图片、视频和 PDF 可选 `resolution="low"`、`"medium"` 或 `"high"`。仅图片支持 `"ultra_high"`。音频不支持此字段。完整格式和大小限制见[官方输入说明](https://aistudio.google.com/docs/decisions-api#input)，实际文件格式、可访问性及请求和媒体大小限制由 Google 校验。

显式输入结构不合法时，会在发送前抛出 `ValueError`；接口请求失败时抛出 `DecisionError`。媒体内容不接受工具调用、思考或对话历史块。OpenAI 适配器只接受其中的图片，限制见上文“显式图片输入”。
