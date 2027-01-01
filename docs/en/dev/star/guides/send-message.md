# Send messages

| Goal | Call |
| --- | --- |
| Reply to a command or message | `yield event.plain_result("OK")` |
| Give immediate feedback while processing | `await event.send(event.plain_result("Working…"))` |
| Notify a chat from a background task | `await self.context.send_message(umo, chain)` |

<span id="passive-messages"></span>

<!--@include: ../../_shared/send-message.md#reply-->

```python
from pathlib import Path

from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Star
from astrbot.api.message_components import Image, Plain


class HelloPlugin(Star):
    @filter.command("menu")
    async def menu(self, event: AstrMessageEvent):
        path = Path(__file__).with_name("menu.png")
        if not path.is_file():
            yield event.plain_result("Menu unavailable.")
            return
        yield event.chain_result([Plain("Menu"), Image.fromFileSystem(path)])
```

To send just an image, use `yield event.image_result(str(path))` or pass an HTTP(S) URL. To send several replies, `yield` one result at a time.

```python
yield event.plain_result("Hello!")
yield event.image_result("https://example.com/image.jpg")
```

<span id="active-messages"></span>

<!--@include: ../../_shared/send-message.md#proactive-->

```python
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.star import Star


class HelloPlugin(Star):
    @filter.command("notifytest")
    async def notify_test(self, event: AstrMessageEvent):
        await event.send(event.plain_result("Sending a test notification…"))
        await self.notify(event.unified_msg_origin)

    async def notify(self, destination: str) -> None:
        chain = MessageChain().message("Test notification received.")
        await self.context.send_message(destination, chain)
```

Save the `event.unified_msg_origin` string and pass it to `notify` later. `send_message` also accepts `event.session`. Passing a raw group ID raises `ValueError`. To attach an image, chain `.file_image("menu.png")` after `.message(...)`.

Toggling conversation isolation can change a chat address. See [messages and events](./listen-message-event.md#event) before saving one long-term.

<!--@include: ../../_shared/send-message.md#media-->

```python
import astrbot.api.message_components as Comp

chain = [
    Comp.At(qq=event.get_sender_id()),
    Comp.Plain("Menu"),
    Comp.Image.fromURL("https://example.com/menu.jpg"),
]
yield event.chain_result(chain)
```

You can also add files, voice messages and local videos to the chain.

```python
Comp.File(file="report.txt", name="report.txt")
Comp.Record(file="voice.wav", url="voice.wav")
Comp.Video.fromFileSystem(path="video.mp4")
```

> [!TIP]
> In the aiocqhttp message adapter, for messages of type `plain`, the `strip()` method is used during sending to remove spaces and line breaks. You can add zero-width spaces `\u200b` before and after the message to resolve this issue.

<!--@include: ../../_shared/send-message.md#buttons-->

```python
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Star
import astrbot.api.message_components as Comp


class HelloPlugin(Star):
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
        if interaction is None or not isinstance(interaction.data, dict):
            return
        if "item_id" not in interaction.data:
            return
        yield event.plain_result(f"Confirmed item: {interaction.data['item_id']}")
```

<!--@include: ../../_shared/send-message.md#behavior-->

Omit the ID in `@filter.button_action()` to match every button callback. Reusing the same `ActionRow` instance preserves its deadline.

<!--@include: ../../_shared/send-message.md#video-->

```python
@filter.command("video")
async def video(self, event: AstrMessageEvent):
    from astrbot.api.message_components import Video

    clip = Video.fromURL("https://example.com/video.mp4")
    yield event.chain_result([clip])
```

For local videos, the protocol client must be able to read the file.

<!--@include: ../../_shared/send-message.md#forward-->

```python
@filter.command("forward")
async def forward(self, event: AstrMessageEvent):
    from astrbot.api.message_components import Node, Plain

    node = Node(
        uin=event.get_sender_id(),
        name=event.get_sender_name(),
        content=[Plain("hi")],
    )
    yield event.chain_result([node])
```

![Sending group forward messages](https://files.astrbot.app/docs/source/images/plugin/image-4.png)
