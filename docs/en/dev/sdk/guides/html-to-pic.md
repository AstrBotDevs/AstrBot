# Render text and HTML as images

Use `self.context.t2i.text()` to turn plain text into an image. For custom fonts, colors and layouts, render a Jinja2 template with `self.context.t2i.html()`. Both calls use the AstrBot host's rendering service. Make sure the host has a working renderer before testing.

## Make a welcome card

Request `render.image` in `metadata.yaml` in the [minimal example](./simple.md).

```yaml
capabilities:
  required:
    - id: render.image
```

Put this code in `main.py` and reload the plugin. Send `/poster` to see the default text template or `/card` to get a card with your display name.

```python
from astrbot_plugin import MessageEvent, Star, on

CARD = """
<div style="padding:32px;background:#eef6ff;color:#16375c">
  <h1>Hello, {{ name | e }}!</h1>
</div>
"""


class Main(Star):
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

## Templates and asset lifetime

- Keep the HTML template in the plugin and pass external values such as display names through `data`. Escape user input in HTML text with `| e` so the browser treats it as text.
- The returned `image` is an `AssetRef` on the host. Pass it directly to `event.image_result()` to [send the image](./send-message.md) without downloading and uploading it again.
- The handler pauses at `yield`. Use `finally` to release a single-use image after submitting the reply, even if the handler exits early. Do not reuse a released reference. The `assets.transfer` permission for releasing assets is granted by default.

[Image rendering API reference](https://astrbotdevs.github.io/astrbot-plugin-sdk/ref/render/)
