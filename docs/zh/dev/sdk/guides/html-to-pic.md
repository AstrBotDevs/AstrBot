# 文转图

用 `self.context.t2i.text()` 将纯文本渲染成图片。如果需要自定义字体、颜色和布局，可以用 `self.context.t2i.html()` 渲染 Jinja2 模板。两者都调用 AstrBot 主机上的渲染服务，运行前请确保主机已配置好该服务。

## 生成欢迎卡片

在[最小实例](./simple.md)的 `metadata.yaml` 中申请 `render.image` 权限。

```yaml
capabilities:
  required:
    - id: render.image
```

将下面的代码放入 `main.py` 并重载插件。发送 `/poster` 查看默认文字模板的效果，发送 `/card` 获取一张带有自己昵称的卡片。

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

## 模板和资源管理

- 让插件提供固定的 HTML 模板，通过 `data` 传入昵称等外部数据。在 HTML 文本中用 `| e` 转义用户输入，避免它被当成标签。
- 返回的 `image` 是主机上的 `AssetRef`，可直接交给 `event.image_result()`。[发送图片](./send-message.md)时无需把文件下载到 Runner 再上传。
- 处理器在 `yield` 处暂停。用 `finally` 在提交回复后释放一次性图片，即使提前结束也能执行清理。释放后不要再次使用该引用。释放资源用到的 `assets.transfer` 默认授予。

[查看图片渲染 API](https://astrbotdevs.github.io/astrbot-plugin-sdk/ref/render/)
