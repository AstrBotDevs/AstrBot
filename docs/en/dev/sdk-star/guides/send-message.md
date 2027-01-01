# Send messages

| Goal | Call | Additional permission |
| --- | --- | --- |
| Reply to a command or message | `return event.plain_result("OK")` | None |
| Give immediate feedback while processing | `await event.reply("Working…")` | `message.send` |
| Notify a chat from a background task | `await self.context.messages.send(umo, "Done")` | `message.send` |

<!--@include: ../../_shared/send-message.md#reply-->

```python
from pathlib import Path

from astrbot_plugin import MessageEvent, Star, on
from astrbot_plugin.message_components import Image, Plain


class HelloPlugin(Star):
    @on.command("menu")
    async def menu(self, event: MessageEvent):
        path = Path(__file__).with_name("menu.png")
        if not path.is_file():
            return event.plain_result("Menu unavailable.", quote=True)
        return event.chain_result([Plain("Menu"), Image.from_file(path)])
```

`quote=True` requests a quote of the original message on platforms that support it.

- For just an image, use `return event.image_result(path)`. The source can be an HTTP(S) URL, a local path, bytes or an `AssetRef`. The SDK automatically uploads local files and bytes.
- To send multiple replies, `yield` each result. The handler resumes when downstream processing finishes for that result.
- To forward an incoming image, reuse its `source` during the same event. Incoming asset references expire when the event ends. [Retain a copy](#assets) before then if you need it later.

<!--@include: ../../_shared/send-message.md#proactive-->

Merge `message.send` into [`metadata.yaml`](./plugin-metadata.md#capabilities), then replace `main.py` with this example.

```yaml
capabilities:
  required:
    - id: message.send
```

```python
from astrbot_plugin import MessageEvent, Star, UMO, on


class HelloPlugin(Star):
    @on.command("notifytest")
    async def notify_test(self, event: MessageEvent):
        await event.reply("Sending a test notification…", quote=True)
        await self.notify(event.umo)

    async def notify(self, destination: UMO) -> None:
        await self.context.messages.send(
            umo=destination, content="Test notification received."
        )
```

`event.reply()` sends directly through the live platform event, bypassing the reply pipeline. Only use it while the original event is active. Returning or yielding the same content afterwards will send a duplicate.

For a background task, save the destination from `event.umo`. Pass it to the `notify` method above to send a notification even after the event ends. Keep the address as a `UMO` object for `messages.send()`.

`await event.reply(...)` returns `None`. `await self.context.messages.send(...)` returns a `SendReceipt` whose `message_id` can be empty. If the destination platform instance is unavailable, the proactive send raises `astrbot_plugin.errors.NotFound`.

Toggling conversation isolation can change a chat address. See [messages and events](./listen-message-event.md#event) before saving one long-term.

<!--@include: ../../_shared/send-message.md#media-->

`event.chain_result()`, `event.reply()` and `self.context.messages.send()` accept a string, a single segment, a sequence of segments or an `astrbot_plugin.messages.MessageChain`. Iterate over the chain to keep segment order. Its `text` property joins only the `Plain` segments.

```python
import astrbot_plugin.message_components as Comp

chain = [
    Comp.At(user_id=event.message.sender.id),
    Comp.Plain("Menu"),
    Comp.Image.from_url("https://example.com/menu.jpg"),
]
return event.chain_result(chain)
```

You can also add files, voice messages and local videos to the chain.

```python
Comp.File.from_file("report.txt", filename="report.txt")
Comp.Record.from_file("voice.wav")
Comp.Video.from_file("video.mp4")
```

For `Image`, `Record`, `Video` and `File`, use `from_url()` for an HTTP(S) URL, `from_file()` for a file on the Runner, or `from_bytes()` for in-memory data. If you already have a host asset, pass it directly to `Image(ref)`.

### Keep an image for another message {#assets}

To use an image in a later message, call `self.context.assets.retain()` before the current event ends. The host creates an independent copy and returns a new `AssetRef`. Saving the original ID alone does not extend its lifetime.

Keep the `message.send` permission from the previous example and replace `main.py` with this code. On a platform that supports mixed text and images, send `/keep_pic` with an image, then `/show_pic` in the same chat. The plugin stores the copy’s ID in [key-value storage](./storage.md#storage-api) and looks up the most recent image for that sender in that chat.

```python
from datetime import timedelta

from astrbot_plugin import MessageEvent, Star, on
from astrbot_plugin.assets import AssetRef
from astrbot_plugin.errors import CapabilityDenied
from astrbot_plugin.message_components import Image


class HelloPlugin(Star):
    @on.command("keep_pic")
    async def keep_pic(self, event: MessageEvent):
        key = f"photo:{event.umo}:{event.message.sender.id}"
        for part in event.message.chain:
            if isinstance(part, Image) and isinstance(part.source, AssetRef):
                copy = await self.context.assets.retain(
                    part.source, lifetime=timedelta(minutes=10)
                )
                await self.context.storage.set(key, copy.id)
                return event.plain_result("Saved for 10 minutes.")
        return event.plain_result("Attach an image to /keep_pic.")

    @on.command("show_pic")
    async def show_pic(self, event: MessageEvent):
        key = f"photo:{event.umo}:{event.message.sender.id}"
        asset_id = await self.context.storage.get(key)
        if not asset_id:
            return event.plain_result("Send /keep_pic with an image first.")
        try:
            await event.reply(Image(AssetRef(id=asset_id)))
        except CapabilityDenied:
            return event.plain_result("Image unavailable. Please save it again.")
```

`assets.transfer` and `storage.kv` are granted by default. The stored ID remains after the copy expires. Send another `/keep_pic` to replace it.

| Operation | Usage |
| --- | --- |
| `await assets.upload(path_or_bytes)` | Create a host asset from a Runner `Path` or bytes. Optionally pass `filename` and `media_type` |
| `await assets.retain(ref)` | Keep an independent copy on the host with its own lifetime |
| `await assets.download(ref)` | Get a local `Path` on the Runner. Delete the downloaded file after use |
| `await assets.release(ref)` | Release a plugin-owned asset early. Do not reuse the reference |
| `async with assets.temporary(path_or_bytes) as ref` | Upload for one use and automatically release on exit |

Here `assets` is `self.context.assets`. Both `upload` and `retain` default to `lifetime="persistent"`, so release the asset when done. Choose `"event"` for the active event, `"temporary"` for one hour, or a positive `timedelta` for a custom duration.

<!--@include: ../../_shared/send-message.md#buttons-->

```python
from astrbot_plugin import MessageEvent, Star, on
import astrbot_plugin.message_components as Comp


class HelloPlugin(Star):
    @on.command("buttons")
    async def buttons(self, event: MessageEvent):
        return event.chain_result([
            Comp.Plain("Choose an action:"),
            Comp.ActionRow(
                buttons=(
                    Comp.Button(
                        id="my_plugin:confirm",
                        label="Confirm",
                        action=Comp.CallbackAction(data={"item_id": 42}),
                        style=Comp.ButtonStyle.PRIMARY,
                    ),
                    Comp.Button(
                        id="my_plugin:docs",
                        label="Docs",
                        action=Comp.UrlAction(url="https://docs.astrbot.app"),
                    ),
                ),
                action_timeout=60,
                fallback_text="Buttons are unavailable here. Use text commands instead.",
            ),
        ])

    @on.button_action("my_plugin:confirm")
    async def confirm(self, event: MessageEvent):
        interaction = event.get_button_interaction()
        if interaction is None or not isinstance(interaction.data, dict):
            return
        if "item_id" not in interaction.data:
            return
        return event.plain_result(f"Confirmed item: {interaction.data['item_id']}")
```

<!--@include: ../../_shared/send-message.md#behavior-->

Omit the ID in `@on.button_action()` to match every button callback. Button handlers do not require `message.receive`.

<!--@include: ../../_shared/send-message.md#video-->

```python
@on.command("video")
async def video(self, event: MessageEvent):
    from astrbot_plugin.message_components import Video

    clip = Video.from_url("https://example.com/video.mp4")
    return event.chain_result([clip])
```

<!--@include: ../../_shared/send-message.md#forward-->

```python
@on.command("forward")
async def forward(self, event: MessageEvent):
    from astrbot_plugin.message_components import Node, Plain

    node = Node(
        sender_id=event.message.sender.id,
        sender_name=event.message.sender.name,
        content=[Plain("hi")],
    )
    return event.chain_result([node])
```

![Sending group forward messages](https://files.astrbot.app/docs/source/images/plugin/image-4.png)
