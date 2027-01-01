# Render text and HTML as images

<span id="basic-usage"></span>

<!--@include: ../../_shared/html-to-pic.md#start-->

```python
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Star

CARD = """
<div style="padding:32px;background:#eef6ff;color:#16375c">
  <h1>Hello, {{ name | e }}!</h1>
</div>
"""


class HelloPlugin(Star):
    @filter.command("poster")
    async def poster(self, event: AstrMessageEvent):
        image = await self.text_to_image("Welcome to AstrBot!")
        yield event.image_result(image)

    @filter.command("card")
    async def card(self, event: AstrMessageEvent):
        image = await self.html_render(
            tmpl=CARD,
            data={"name": event.get_sender_name()},
        )
        yield event.image_result(image)
```

<span id="customization-html-based"></span>

<!--@include: ../../_shared/html-to-pic.md#template-->

`self.text_to_image()` and `self.html_render()` return image URLs by default. Set `return_url=False` to get a local path. Pass `umo=event.unified_msg_origin` to either method to use the current chat’s rendering settings.

<!--@include: ../../_shared/html-to-pic.md#todo-->

Pass `options={"type": "png", "full_page": True}` to `self.html_render()`. Use `self.text_to_image(text, template_name="...")` to select a plain-text template.

<!--@include: ../../_shared/html-to-pic.md#options-->
