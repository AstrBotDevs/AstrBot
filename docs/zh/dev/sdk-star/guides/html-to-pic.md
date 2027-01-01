# 文转图

<!--@include: ../../_shared/html-to-pic.md#start-->

先在 [`metadata.yaml`](./plugin-metadata.md#capabilities) 中申请 `render.image`。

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

- 返回的 `image` 是主机上的 `AssetRef`，可直接交给 `event.image_result()`。[发送图片](./send-message.md)时无需把文件下载到 Runner 再上传。
- 处理器在 `yield` 处暂停。用 `finally` 在提交回复后释放一次性图片，即使提前结束也能执行清理。释放后不要再次使用该引用。释放资源用到的 `assets.transfer` 默认授予。

<!--@include: ../../_shared/html-to-pic.md#todo-->

`self.context.t2i.text()` 使用主机上的文字模板。想切换模板时，从 `astrbot_plugin.render` 导入 `TextRenderOptions`，把 `/poster` 中生成图片的那一行替换为下面的调用。将 `welcome` 换成主机上已有的模板名称。

```python
from astrbot_plugin.render import TextRenderOptions

image = await self.context.t2i.text(
    "Welcome to AstrBot!",
    options=TextRenderOptions(template_name="welcome"),
)
```

`self.context.t2i.html()` 通过 `RenderOptions.extra` 把截图参数传给渲染器。例如，使用最初的欢迎卡片模板，将 `/card` 中生成图片的部分换成以下代码，保留原有的 `try...finally` 发送和释放逻辑。

```python
from astrbot_plugin.render import RenderOptions

image = await self.context.t2i.html(
    template=CARD,
    data={"name": event.message.sender.name},
    options=RenderOptions(extra={"type": "png", "full_page": True}),
)
```

要把成品下载到 Runner 或留存供后续发送，参见[资源的下载和留存](./send-message.md#assets)。

<!--@include: ../../_shared/html-to-pic.md#options-->
