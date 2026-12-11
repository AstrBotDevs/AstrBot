---
outline: deep
---

# Developing a Platform Adapter

AstrBot supports integrating custom platform adapters as plugins, allowing you to connect platforms that are not built in — such as Bilibili private messages, Minecraft, or internal IM systems.

We will use a platform called `FakePlatform` as an example.

First, add `fake_platform_adapter.py` and `fake_platform_event.py` to your plugin directory. The former handles the platform adapter implementation, while the latter defines the platform event.

## Platform Adapter

Assume FakePlatform's client SDK looks like this:

```py
import asyncio


class FakeClient:
    """Simulates a messaging platform that sends a message every 5 seconds"""

    def __init__(self, token: str, username: str):
        self.token = token
        self.username = username
        # ...

    async def start_polling(self):
        while True:
            await asyncio.sleep(5)
            await getattr(self, "on_message_received")(
                {
                    "bot_id": "123",
                    "content": "new message",
                    "username": "zhangsan",
                    "userid": "123",
                    "message_id": "asdhoashd",
                    "group_id": "group123",
                }
            )

    async def send_text(self, to: str, message: str):
        print("Message sent:", to, message)

    async def send_image(self, to: str, image_path: str):
        print("Image sent:", to, image_path)
```

Now create `fake_platform_adapter.py`:

```py
import asyncio

# Before AstrBot v4.30.0:
# from astrbot.core.platform.message_session import MessageSesion as MessageSession
from astrbot.api.platform import (
    Platform,
    AstrBotMessage,
    MessageMember,
    MessageSession,
    PlatformMetadata,
    MessageType,
    register_platform_adapter,
)
from astrbot.api.event import MessageChain
from astrbot.api.message_components import (
    Plain,
    Image,
    Record,
)  # Message chain components, import as needed
from astrbot.api import logger
from .client import FakeClient
from .fake_platform_event import FakePlatformEvent


# Register the platform adapter. First param: platform name, second: description, third: non-empty default config template.
# For non-streaming platforms, set support_streaming_message=False in BOTH the decorator AND self.meta()!
@register_platform_adapter(
    "fake",
    "fake adapter",
    default_config_tmpl={"token": "your_token", "username": "bot_username"},
    support_streaming_message=False,
)
class FakePlatformAdapter(Platform):
    def __init__(
        self, platform_config: dict, platform_settings: dict, event_queue: asyncio.Queue
    ) -> None:
        super().__init__(platform_config, event_queue)
        self.settings = platform_settings  # platform_settings: platform settings

    async def send_by_session(
        self, session: MessageSession, message_chain: MessageChain
    ):
        # Invoked by proactive sends (context.send_message / Cron active jobs)
        for seg in message_chain.chain:
            if isinstance(seg, Plain):
                await self.client.send_text(to=session.session_id, message=seg.text)
            elif isinstance(seg, Image):
                img_path = await seg.convert_to_file_path()
                await self.client.send_image(to=session.session_id, image_path=img_path)
        await super().send_by_session(session, message_chain)

    def meta(self) -> PlatformMetadata:
        # Must be implemented. Note: self.meta() does NOT inherit support_streaming_message / support_ui_interaction from the decorator.
        return PlatformMetadata(
            name="fake",
            description="fake adapter",
            id=self.config.get("id", "fake"),
            support_streaming_message=False,
        )

    def create_event(self, message: AstrBotMessage) -> FakePlatformEvent:
        # MUST be synchronous (def, NOT async def); used by StarTools.create_event() for synthetic events.
        return FakePlatformEvent(
            message_str=message.message_str,
            message_obj=message,
            platform_meta=self.meta(),
            session_id=message.session_id,
            client=self.client,
        )

    async def run(self):
        # Must be implemented. This is the main logic.

        # FakeClient is defined by us — this is just an example. This is its callback function.
        async def on_received(data):
            logger.info(data)
            abm = await self.convert_message(data=data)  # Convert to AstrBotMessage
            await self.handle_msg(abm)

        # Initialize FakeClient
        self.client = FakeClient(self.config["token"], self.config["username"])
        self.client.on_message_received = on_received
        await (
            self.client.start_polling()
        )  # Continuously listens for messages; this is a blocking call.

    async def convert_message(self, data: dict) -> AstrBotMessage:
        # Convert the platform message to AstrBotMessage.
        # The degree of adaptation is reflected here. Different platforms have different message
        # structures; convert accordingly.
        abm = AstrBotMessage()
        abm.type = (
            MessageType.GROUP_MESSAGE
        )  # Also MessageType.FRIEND_MESSAGE for private chats. Analyze per platform. Important!
        abm.group_id = data["group_id"]  # Can be omitted for private chats
        abm.message_str = data["content"]  # Plain text message. Important!
        abm.sender = MessageMember(
            user_id=data["userid"], nickname=data["username"]
        )  # Sender. Important!
        abm.message = [
            Plain(text=data["content"])
        ]  # Message chain. Append other message types as needed. Important!
        abm.raw_message = data  # Raw message.
        abm.self_id = data["bot_id"]
        # Use group_id as session_id for group chats (sender ID for private chats) so group members share one group session
        abm.session_id = data["group_id"] if abm.type == MessageType.GROUP_MESSAGE else data["userid"]
        abm.message_id = data["message_id"]  # Message ID.

        return abm

    async def handle_msg(self, message: AstrBotMessage):
        # Handle the message
        message_event = self.create_event(message)
        self.commit_event(
            message_event
        )  # Submit the event to the event queue. Don't forget this!
```


`fake_platform_event.py`:

```py
from astrbot.api.event import AstrMessageEvent, MessageChain
from astrbot.api.platform import AstrBotMessage, PlatformMetadata
from astrbot.api.message_components import Plain, Image
from .client import FakeClient


class FakePlatformEvent(AstrMessageEvent):
    def __init__(
        self,
        message_str: str,
        message_obj: AstrBotMessage,
        platform_meta: PlatformMetadata,
        session_id: str,
        client: FakeClient,
    ):
        super().__init__(message_str, message_obj, platform_meta, session_id)
        self.client = client

    async def send(self, message: MessageChain):
        for i in message.chain:  # Iterate over the message chain
            if isinstance(i, Plain):  # If it's a text message
                await self.client.send_text(to=self.get_sender_id(), message=i.text)
            elif isinstance(i, Image):  # If it's an image
                # convert_to_file_path() resolves supported media refs through
                # the shared media utilities.
                img_path = await i.convert_to_file_path()
                await self.client.send_image(
                    to=self.get_sender_id(), image_path=img_path
                )

        await super().send(
            message
        )  # Must be called at the end to invoke the parent class's send method.

    async def send_streaming(self, generator, use_fallback: bool = False):
        # Base AstrMessageEvent.send_streaming() is a no-op!
        # Always override this even for non-streaming adapters so streaming LLM replies are buffered and sent rather than dropped.
        buffer = MessageChain()
        async for chain in generator:
            buffer.chain.extend(chain.chain)
        if buffer.chain:
            await self.send(buffer)
        await super().send_streaming(generator, use_fallback)
```

## Media Message Handling

Platform adapters do not need to reimplement media parsing for every platform. Convert the platform message into AstrBot message components, and put the media reference in the component's `file` / `url` field. The supported reference forms are:

- Local path, such as `/tmp/a.jpg`
- Standard `file:` URI, such as `file:///tmp/a.jpg`
- HTTP(S) URL, such as `https://example.com/a.jpg`
- `base64://`, such as `base64://iVBORw0KGgo...`
- Data URI, such as `data:image/png;base64,iVBORw0KGgo...`
- Legacy bare base64, such as `iVBORw0KGgo...`; supported for compatibility, but new code should not generate it intentionally

If you already have a local file, prefer the component factory methods. They generate standard `file:` URIs:

```py
from astrbot.api.message_components import Image, Record, Video

abm.message.append(Image.fromFileSystem("/tmp/image.png"))
abm.message.append(Record.fromFileSystem("/tmp/audio.wav"))
abm.message.append(Video.fromFileSystem("/tmp/video.mp4"))
```

If the platform gives you an accessible URL, pass it directly to the component:

```py
abm.message.append(Image(file=image_url, url=image_url))
abm.message.append(Record(file=audio_url, url=audio_url))
abm.message.append(Video(file=video_url, url=video_url))
```

Before plugins and LLM providers see the event, AstrBot's preprocess stage tries to normalize media in the message chain:

- `Image` is materialized through the shared media utilities and converted to JPEG when needed.
- `Record` is materialized through the shared media utilities and converted to WAV when needed.
- `Image` / `Record` inside `Reply` chains are normalized in the same way.
- Temporary files created by core are attached to the current event and cleaned up when the event finishes.

When sending messages, if the platform SDK needs a local file path, call the component's `convert_to_file_path()` instead of writing checks like `path.startswith("file://")`:

```py
if isinstance(i, Image):
    image_path = await i.convert_to_file_path()
    await self.client.send_image(to=self.get_sender_id(), image_path=image_path)
elif isinstance(i, Record):
    audio_path = await i.convert_to_file_path()
    await self.client.send_audio(to=self.get_sender_id(), audio_path=audio_path)
elif isinstance(i, Video):
    video_path = await i.convert_to_file_path()
    await self.client.send_video(to=self.get_sender_id(), video_path=video_path)
```

If the adapter downloads platform media into AstrBot's temporary directory by itself, register the path on the event after creating it so the file does not remain after the event finishes:

```py
message_event.track_temporary_local_file(temp_media_path)
```

Finally, in `main.py`, simply import the `fake_platform_adapter` module during initialization. The decorator will handle registration automatically.

```py
from astrbot.api.star import Context, Star


class MyPlugin(Star):
    def __init__(self, context: Context):
        super().__init__(context)
        from .fake_platform_adapter import FakePlatformAdapter  # noqa
```

Once set up, run AstrBot:

![image](https://files.astrbot.app/docs/source/images/plugin-platform-adapter/QQ_1738155926221.png)

The `fake` adapter we created now appears here.

![image](https://files.astrbot.app/docs/source/images/plugin-platform-adapter/QQ_1738155982211.png)

After starting, you can see it working correctly:

![image](https://files.astrbot.app/docs/source/images/plugin-platform-adapter/QQ_1738156166893.png)

## Advanced Options & Lifecycle

`@register_platform_adapter` also accepts these optional parameters:

- `adapter_display_name`: display name shown in the WebUI.
- `logo_path`: logo path (`>= v4.3.0`). **Resolved relative to the directory containing the adapter's `.py` file, NOT the plugin root** (if your adapter lives in `adapters/my_adapter.py`, resolve relative to `adapters/`).
- `support_streaming_message`: whether native streaming replies are supported (defaults to `True`; for non-streaming platforms, set `False` in **both** the decorator and `self.meta()`, and override `send_streaming` on your event class).
- `i18n_resources` / `config_metadata`: custom form metadata and localization resources (`>= v4.16.0`, see schema below).
- `support_ui_interaction`: whether interactive plugin views and `@filter.ui_action` callbacks are supported (`>= v4.30.0`; must also be set in `self.meta()`, see [Interactive message component](./star/guides/plugin-views/chat-message.md)).

`Platform` subclasses can optionally override `async def terminate(self)` (clean up connections on reload/shutdown), **synchronous `def create_event(self, message)`** (used by `StarTools.create_event`, `>= v4.26.0`), and `async def webhook_callback(self, request)` (unified webhook mode). Note that `MessageSession.platform_id` is `init=False` read-only—pass `MessageSession(platform_name=<platform_id>, message_type=..., session_id=...)` when constructing a `MessageSession`.

### Unified Webhook Mode (`webhook_callback`)

Receive unauthenticated third-party platform webhooks via `GET` and `POST`:

- **Endpoint URLs**: `/api/platform/webhook/{webhook_uuid}` and `/api/v1/webhooks/platforms/{webhook_uuid}`.
- **Required config keys for custom adapters**: Automatic UUID generation only covers 8 built-in platforms. Custom adapters **must** include `"unified_webhook_mode": True` and `"webhook_uuid"` in `default_config_tmpl` (or override `unified_webhook()`), otherwise all webhook requests return 404.
- **`request` is a `DashboardRequest` object** (not FastAPI `Request` or `astrbot.api.web.request`):
  - Query params: `request.args.get("key", default=None)` (not `query_params`)
  - Body/JSON: `await request.get_data() -> bytes`, `await request.get_json(silent=True)`, `await request.form`, `await request.files`
  - Metadata: `request.method`, `request.path`, `request.headers`, `request.cookies`, `request.content_type`, `request.remote_addr`
- **Return values**: `str`, `bytes`, `dict`, `list`, `(content, status_code)`, `(content, status_code, headers_dict)`, or a FastAPI `Response`.
- **Keep `run()` alive**: wait on an `asyncio.Event` in `run()` and set it in `terminate()`.

```python
@register_platform_adapter(
    "my_webhook",
    "Webhook platform example",
    default_config_tmpl={
        "unified_webhook_mode": True,
        "webhook_uuid": "replace-with-your-uuid",
        "my_webhook_secret": "",
    },
    support_streaming_message=False,
)
class MyWebhookAdapter(Platform):
    def __init__(self, platform_config, platform_settings, event_queue):
        super().__init__(platform_config, event_queue)
        self._shutdown = asyncio.Event()

    async def run(self):
        await self._shutdown.wait()

    async def terminate(self):
        self._shutdown.set()

    async def webhook_callback(self, request):
        if request.method == "GET":
            return request.args.get("challenge", ""), 200
        raw_body = await request.get_data()
        payload = await request.get_json(silent=True) or {}
        # Verify signature, convert to AstrBotMessage, and call self.commit_event(...)
        return {"ok": True}, 200
```

### Custom Form Metadata & i18n (`config_metadata` & `i18n_resources`)

- Requires a non-empty `default_config_tmpl`, otherwise `config_metadata` and `i18n_resources` are ignored.
- `config_metadata` is merged into a single global dictionary shared by **all** platforms—always prefix custom keys with `<adapter_name>_` (e.g. `"my_webhook_secret"`) rather than generic names like `"token"` or `"url"`, which overwrite other adapters' fields!
- `i18n_resources` uses `{ "<locale>": { "<field_key>": { "description": "...", "hint": "...", "labels": [...] } } }`. Whenever `i18n_resources` is non-empty, supply translations for every attribute declared in `config_metadata` across supported locales so missing entries do not render as raw translation keys.

```python
config_metadata = {
    "my_webhook_secret": {
        "type": "string",
        "description": "Signing Secret",
        "hint": "Used to verify webhook signatures",
        "secret": True,
    }
}
i18n_resources = {
    "zh-CN": {"my_webhook_secret": {"description": "签名密钥", "hint": "用于校验 Webhook 回调签名"}},
    "en-US": {"my_webhook_secret": {"description": "Signing Secret", "hint": "Used to verify webhook signatures"}},
}
```
