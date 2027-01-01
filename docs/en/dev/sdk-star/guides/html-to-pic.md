# Render text and HTML as images

<!--@include: ../../_shared/html-to-pic.md#start-->

First request `render.image` in [`metadata.yaml`](./plugin-metadata.md#capabilities).

```yaml
capabilities:
  required:
    - id: render.image
```

```python
from astrbot_plugin import MessageEvent, Star, on

CARD = """
<div style="padding:32px;background:#eef6ff;color:#16375c">
  <h1>Hello, {{ name | e }}!</h1>
</div>
"""


class HelloPlugin(Star):
    @on.command("poster")
    async def poster(self, event: MessageEvent):
        image = await self.context.t2i.text("Welcome to AstrBot!")
        try:
            yield event.image_result(image)
        finally:
            await self.context.assets.release(image)

    @on.command("card")
    async def card(self, event: MessageEvent):
        image = await self.context.t2i.html(
            template=CARD,
            data={"name": event.message.sender.name},
        )
        try:
            yield event.image_result(image)
        finally:
            await self.context.assets.release(image)
```

<!--@include: ../../_shared/html-to-pic.md#template-->

- The returned `image` is an `AssetRef` on the host. Pass it directly to `event.image_result()` to [send the image](./send-message.md) without downloading and uploading it again.
- The handler pauses at `yield`. Use `finally` to release a single-use image after submitting the reply, even if the handler exits early. Do not reuse a released reference. The `assets.transfer` permission for releasing assets is granted by default.

<!--@include: ../../_shared/html-to-pic.md#todo-->

`self.context.t2i.text()` uses a text template on the host. To choose one, import `TextRenderOptions` from `astrbot_plugin.render` and replace the image assignment in `/poster` with the following call. Use the name of an installed template in place of `welcome`.

```python
from astrbot_plugin.render import TextRenderOptions

image = await self.context.t2i.text(
    "Welcome to AstrBot!",
    options=TextRenderOptions(template_name="welcome"),
)
```

For `self.context.t2i.html()`, pass screenshot settings in `RenderOptions.extra`. With the original welcome card template, replace the image assignment in `/card` with the following code. Keep the `try...finally` block to send and release the image.

```python
from astrbot_plugin.render import RenderOptions

image = await self.context.t2i.html(
    template=CARD,
    data={"name": event.message.sender.name},
    options=RenderOptions(extra={"type": "png", "full_page": True}),
)
```

To download the result to the Runner or keep a copy for later, see [asset handling](./send-message.md#assets).

<!--@include: ../../_shared/html-to-pic.md#options-->
