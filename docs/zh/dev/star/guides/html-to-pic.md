# 文转图

<span id="基本"></span>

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

<span id="自定义-基于-html"></span>

<!--@include: ../../_shared/html-to-pic.md#template-->

`self.text_to_image()` 和 `self.html_render()` 默认返回图片 URL，传入 `return_url=False` 可以获得本地路径。两者都可以传 `umo=event.unified_msg_origin` 使用当前会话的渲染配置。

<!--@include: ../../_shared/html-to-pic.md#todo-->

在 `self.html_render()` 中传入 `options={"type": "png", "full_page": True}`。纯文本模板可以通过 `self.text_to_image(text, template_name="...")` 指定。

<!--@include: ../../_shared/html-to-pic.md#options-->
