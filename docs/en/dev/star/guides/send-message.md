# Sending Messages

> **Quick choice**:
> - Reply inside message handlers (`@filter.command`, etc.) or `@filter.llm_tool`: `yield event.plain_result(...)` / `image_result(...)` / `chain_result(...)`.
> - Reply inside **hooks that do not support `yield`** (`on_llm_request`, `on_agent_done`, etc.) or `@session_waiter` callbacks: `await event.send(MessageChain(...))`.
> - Push proactively from background tasks or cron jobs: `await self.context.send_message(umo, MessageChain(...))`.

## Passive Messages

Passive messages refer to the bot responding to messages reactively.

```python
@filter.command("helloworld")
async def helloworld(self, event: AstrMessageEvent):
    yield event.plain_result("Hello!")
    yield event.plain_result("你好！")

    yield event.image_result("path/to/image.jpg")  # Must be str, not pathlib.Path
    yield event.image_result(
        "https://example.com/image.jpg"
    )  # Send an image from URL, must start with http or https
```

> [!WARNING]
> **Never `yield MessageChain(...)` directly**: the pipeline only dispatches `MessageEventResult` and silently drops plain `MessageChain`. Always `yield event.plain_result(...)`, `event.image_result(...)`, `event.chain_result([...])`, or `event.make_result()...`. Also `event.image_result()` accepts only a local file path `str` or `http(s)://` URL (not `Path`, `file://`, or `base64://`), and `await event.send(...)` requires a `MessageChain` (not a raw `str`).

## Active Messages

Active messages refer to the bot proactively pushing messages. Some platforms may not support active message sending.

For scheduled tasks or when you don't want to send messages immediately, you can use `event.unified_msg_origin` to get a string and store it, then use `self.context.send_message(unified_msg_origin, chains)` to send messages when needed.

```python
from astrbot.api.event import MessageChain


@filter.command("helloworld")
async def helloworld(self, event: AstrMessageEvent):
    umo = event.unified_msg_origin
    message_chain = MessageChain().message("Hello!").file_image("path/to/image.jpg")
    sent = await self.context.send_message(umo, message_chain)
    # `sent` is bool indicating whether a matching running platform adapter was found; bypasses ResultDecorateStage
```

With this feature, you can store the `unified_msg_origin` and send messages when needed.

> [!TIP]
> About unified_msg_origin.
> `unified_msg_origin` is a string that records the unique ID of a session. AstrBot uses it to identify which messaging platform and which session it belongs to. This allows messages to be sent to the correct session when using `send_message`. For more about MessageChain, see the next section.

> [!WARNING]
> `unified_msg_origin` embeds the `session_id`, and the `session_id` of group messages changes format when **Isolate Conversation** (`platform_settings.unique_session`) is enabled. Before storing a `unified_msg_origin` long-term, check whether your plugin needs it to stay stable across that setting; use `event.get_group_id()` when you need to target a group. See [Handling Message Events](./listen-message-event.md) for the exact formats. The rewrite only applies on platforms that support isolation.
> `event.get_group_id()` is for group identification only and is **not** a valid `Context.send_message` target; that argument must be a `unified_msg_origin` or a `MessageSession`, and a raw group ID raises `ValueError`.

## Rich Media Messages

AstrBot supports sending rich media messages such as images, audio, videos, etc. Use `MessageChain` to construct messages.

```python
import astrbot.api.message_components as Comp


@filter.command("helloworld")
async def helloworld(self, event: AstrMessageEvent):
    chain = [
        Comp.At(qq=event.get_sender_id()),  # Mention the message sender
        Comp.Plain("Check out this image:"),
        Comp.Image.fromURL("https://example.com/image.jpg"),  # Send image from URL
        Comp.Image.fromFileSystem(
            "path/to/image.jpg"
        ),  # Send image from local file system
        Comp.Plain("This is an image."),
    ]
    yield event.chain_result(chain)
```

The above constructs a `message chain`, which will ultimately send a message containing both images and text while preserving the order.

> [!TIP]
> In the aiocqhttp message adapter, for messages of type `plain`, the `strip()` method is used during sending to remove spaces and line breaks. You can add zero-width spaces `\u200b` before and after the message to resolve this issue.

Similarly,

**Quote Reply (`Reply`)**

```python
# Send a quote-reply (always pair with a non-empty Plain or media segment; yielding Reply alone is dropped)
yield event.chain_result([
    Comp.Reply(id=event.message_obj.message_id),
    Comp.Plain("Got your message!"),
])

# Read an inbound quoted message
for seg in event.get_messages():
    if isinstance(seg, Comp.Reply):
        quoted_text = seg.message_str or ""
        quoted_sender = seg.sender_id
```

**File (`File`)**

`File` has no `from*` factory methods and requires `name`. For remote files, pass **`url=` instead of `file=`**. Inside async handlers, always call `await seg.get_file()` because accessing `.file` refuses to block the running event loop and returns `""`:

```python
# Outbound local / remote file
local_file = Comp.File(name="report.txt", file="path/to/report.txt")
remote_file = Comp.File(name="report.pdf", url="https://example.com/report.pdf")

# Download an inbound file in an async handler and schedule cleanup at event end
local_path = await file_seg.get_file()
if local_path:
    event.track_temporary_local_file(local_path)
```

> [!TIP]
> **Inbound temp files & background tasks**: AstrBot deletes tracked inbound media temp files in the event pipeline's `finally` block as soon as handling finishes. Before handing an inbound file path to a background `asyncio.create_task()`, call `event.untrack_temporary_local_file(path)` (`>= v4.28.1`) and delete the file manually when the background task completes.

**Audio (`Record`)**

```python
# Supports fromFileSystem / fromURL / fromBase64 (no fromBytes/fromIO).
# Note: RespondStage always dispatches Record separately from other message segments.
rec = Comp.Record.fromFileSystem("path/to/record.wav")
rec_url = Comp.Record.fromURL("https://example.com/voice.mp3")
```

**Video (`Video`)**

```python
# Supports fromFileSystem / fromURL / fromBase64 (no fromBytes, fromIO, or convert_to_base64).
video_local = Comp.Video.fromFileSystem(path="path/to/video.mp4")
video_remote = Comp.Video.fromURL(url="https://example.com/video.mp4")
```

> [!NOTE]
> `register_to_file_service()` on `Image`/`Record`/`Video`/`File` requires `callback_api_base` to be configured (raises an exception otherwise). `convert_to_file_path()` materializes files under `data/temp/`; register temporary paths with `event.track_temporary_local_file()` if you want automatic cleanup.

## Interactive Buttons (`>= v4.29.4`)

Create button actions and styles with `Button.CallbackAction`, `Button.UrlAction`, and `Button.Style`. `ActionRow` is a separate message component.

Wrap `Button` components in an `ActionRow` and handle clicks with `@filter.button_action("button ID")`. Add these methods to an existing `Star` plugin class.

Current platform support:

| Support | Platforms |
| --- | --- |
| Callback and URL buttons | QQ Official Bot, Telegram, Lark, DingTalk, Discord, Slack, LINE, KOOK, Satori, WeCom (including WeChat Customer Service), WeCom AI Bot, WebChat |
| Callback buttons; URL actions appear as regular links | Mattermost |
| Text or link fallback without button callbacks | OneBot v11 (aiocqhttp), Misskey, Weixin Official Account, Weixin Personal (weixin_oc) |

Satori button support depends on the connected platform and client. Mattermost callback buttons require a callback URL reachable by the Mattermost server. For platforms using text fallbacks, set `fallback_text` to explain the available text commands.

```python
from astrbot.api.event import AstrMessageEvent, filter
import astrbot.api.message_components as Comp


@filter.command("buttons")
async def buttons(self, event: AstrMessageEvent):
    yield event.chain_result([
        Comp.Plain("Choose an action:"),
        Comp.ActionRow(
            buttons=[
                Comp.Button(
                    id="my_plugin:confirm",
                    label="Confirm",
                    action=Comp.Button.CallbackAction(data={"item_id": 42}),
                    style=Comp.Button.Style.PRIMARY,
                ),
                Comp.Button(
                    id="my_plugin:docs",
                    label="Docs",
                    action=Comp.Button.UrlAction(url="https://docs.astrbot.app"),
                ),
            ],
            action_timeout=60,
            fallback_text="Buttons are unavailable here. Use text commands instead.",
        ),
    ])


@filter.button_action("my_plugin:confirm")
async def confirm(self, event: AstrMessageEvent):
    interaction = event.get_button_interaction()
    if interaction is None:
        return
    yield event.plain_result(f"Confirmed item: {interaction.data['item_id']}")
```

- `action_timeout` is the lifetime of the row's callback buttons in seconds. It must be a finite positive number; the default `None` means unlimited. The shared deadline starts when the row is first rendered for sending. Reusing the same `ActionRow` instance preserves its deadline; create a new instance to start a new lifetime.
- The deadline is persisted with the callback data and survives restarts. Expired clicks receive “按钮已过期，请重新发起操作。 / This button has expired. Please start again.” without running plugin handlers. Telegram uses an alert; Discord and Slack use replies visible only to the clicking user. Other platforms send a message, with WeCom AI Bot updating its card. Repeated expired clicks also receive the notice. Operations already accepted can finish, and buttons may remain visible in the original message.
- `Button.Style` values: `DEFAULT`, `PRIMARY`, `SUCCESS`, `DANGER`.
- `Button.CallbackAction.data` must be strict JSON (no `NaN`, `Inf`, `set`, or `bytes`) and is returned as `interaction.data` (which may be `None`). `ButtonInteraction` exposes `action_id: str`, `data: Any | None`, `interaction_id: str`, `source_message_id: str | None`, and `callback_data: str | None`. Prefix `Button.id` with your plugin name to avoid collisions.
- `Button.UrlAction` opens a link without invoking a plugin callback and is unaffected by `action_timeout`. `fallback_text` is used on platforms without button support, rather than as an expiry notice.
- `@filter.button_action()` without an ID matches all button callbacks. Button click events are isolated in the pipeline: they **only** trigger `@filter.button_action` handlers and never reach regular message listeners or the default LLM.
- **Never yield `ActionRow` alone**: `RespondStage` does not treat `ActionRow`, `Button`, `AtAll`, or `Reply` as non-empty content on their own—always include at least one non-empty `Comp.Plain(...)` or media component in the yielded chain.

## Sending Video Messages

```python
from astrbot.api.event import filter, AstrMessageEvent


@filter.command("test")
async def test(self, event: AstrMessageEvent):
    from astrbot.api.message_components import Video

    # fromFileSystem requires the user's protocol client and bot to be on the same system.
    video = Video.fromFileSystem(path="test.mp4")
    # More universal approach
    video = Video.fromURL(url="https://example.com/video.mp4")
    yield event.chain_result([video])
```

![Sending video messages](https://files.astrbot.app/docs/source/images/plugin/db93a2bb-671c-4332-b8ba-9a91c35623c2.png)

## `MessageChain` Builder & Platform Controls

`MessageChain` supports fluent chaining and per-message rendering flags:

```python
from astrbot.api.event import MessageChain

# Proactive sends (context.send_message / event.send)
chain = (
    MessageChain()
    .at("Alice", "123456")            # >= v3.5.1
    .message(" Here is your report")
    .file_image("path/to/report.png")
    .use_markdown(False)              # >= v4.24.2; force plain text on QQ Official (defaults to Markdown in v4.30.0+)
)
await self.context.send_message(event.unified_msg_origin, chain)

# Passive reply text-to-image toggle (use_t2i only applies to yielded MessageEventResult above the word threshold)
yield event.make_result().message("Long report content...").use_t2i(False)
```

Available helpers: `message()`, `at()`, `at_all()`, `url_image()`, `file_image()`, `base64_image()` (pass raw Base64 without `base64://` or `data:image/...;base64,` prefixes), `use_t2i()` (ignored by `event.send()` and `context.send_message()`; use `await self.text_to_image()` to render short text unconditionally), `use_markdown()`, `derive()` (always returns a plain `MessageChain`; `chain=None` returns an empty chain), `squash_plain()` (returns `None` when empty), and `get_plain_text()` (joins `Plain` segments with `" "`). (`MessageChain.error()` is deprecated; use `message()` instead.)

## Streaming, Reactions, and Typing Indicators

### Streaming (`>= v3.5.3`)

Each item yielded by the async generator must be a `MessageChain` containing **incremental delta text** (not raw `str` and not cumulative text). Yield `MessageChain(type="break")` to flush a segment on native streaming platforms.

- On non-streaming adapters: `use_fallback=False` buffers all chunks into **one** combined message at the end, whereas `use_fallback=True` enables **real-time sentence-segmented delivery**.
- When returning a stream passively via `MessageEventResult.set_async_stream(gen())`, you **must also chain** `.set_result_content_type(ResultContentType.STREAMING_RESULT)`.

```python
from astrbot.api.event import MessageChain, ResultContentType
import astrbot.api.message_components as Comp


async def stream_gen():
    for delta in ["Hello, ", "this is a streamed reply."]:
        yield MessageChain([Comp.Plain(delta)])


# Option 1: send stream directly
await event.send_streaming(stream_gen(), use_fallback=True)

# Option 2: yield streaming MessageEventResult
yield (
    event.make_result()
    .set_async_stream(stream_gen())
    .set_result_content_type(ResultContentType.STREAMING_RESULT)
)
```

### Reactions & Typing Indicators

- **Reactions** (`>= v4.3.0`): `await event.react(emoji)`. Native reactions are implemented only on `discord`, `telegram`, and `lark`—note that **`lark` expects Feishu `emoji_type` enum names (such as `"THUMBSUP"` or `"SMILE"`), not Unicode `"👍"`**. All other 17 built-in adapters fall back to sending a normal chat message and suppressing the default LLM.
- **Typing status**: `await event.send_typing()` (`>= v4.16.0`, implemented on `telegram`, `webchat`, and `weixin_oc`) and `await event.stop_typing()` (`>= v4.22.2`, `weixin_oc` only); silent no-ops elsewhere.

## Sending Group Forward Messages

> Most platforms do not support this message type. Current support: OneBot v11

Use `Node` for a single node or `Nodes` (`>= v3.4.31`) for multiple forwarded nodes:

```py
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.message_components import Image, Node, Nodes, Plain


@filter.command("test")
async def test(self, event: AstrMessageEvent):
    nodes = Nodes(
        nodes=[
            Node(
                uin="905617992",
                name="Soulter",
                content=[Plain("hi"), Image.fromFileSystem("test.jpg")],
            ),
            Node(
                uin="905617992",
                name="Soulter",
                content=[Plain("Second forwarded entry")],
            ),
        ]
    )
    yield event.chain_result([nodes])
```

![Sending group forward messages](https://files.astrbot.app/docs/source/images/plugin/image-4.png)
