
# 文转图

> [!TIP]
> 为了方便开发，您可以使用 [AstrBot Text2Image Playground](https://t2i-playground.astrbot.app/) 在线可视化编辑和测试 HTML 模板。

## 基本

AstrBot 支持将文字渲染成图片。

```python
@filter.command("image")  # 注册一个 /image 指令，接收 text 参数。
async def on_image(self, event: AstrMessageEvent, text: str):
    # 传入 umo 可遵循该会话绑定配置文件的文转图模板与渲染端点（>= v4.29.0）
    # 可选内置 template_name: "base" | "astrbot_powershell" | "astrbot_vitepress"（不含 .html 后缀）
    url_or_path = await self.text_to_image(
        text,
        template_name="astrbot_vitepress",
        umo=event.unified_msg_origin,
    )
    # 推荐直接传给 event.image_result()，可同时兼容远程 URL 与本地回退路径
    yield event.image_result(url_or_path)
```

> [!TIP]
> - 当远程文转图服务不可用时，`text_to_image(..., return_url=True)` 会自动回退到本地渲染并返回**本地文件路径**而非 URL；因此不要把返回值直接传给 `Comp.Image.fromURL()`，请使用 `event.image_result(result)`。
> - 如需更底层的渲染控制，可直接访问 `self.context.html_renderer`（注意其 `render_t2i()` / `render_custom_template()` 默认 `return_url=False`，与 `Star` 方法相反；且不要使用已废弃的 `astrbot.api.html_renderer`）。

![image](https://files.astrbot.app/docs/source/images/plugin/image-3.png)

## 自定义(基于 HTML)

如果你觉得上面渲染出来的图片不够美观，你可以使用自定义的 HTML 模板来渲染图片。

AstrBot 支持使用 `HTML + Jinja2` 的方式来渲染文转图模板。

```py{7}
# 自定义的 Jinja2 模板，支持 CSS
TMPL = """
<div style="font-size: 32px;">
<h1 style="color: black">Todo List</h1>

<ul>
{% for item in items %}
    <li>{{ item }}</li>
{% endfor %}
</div>
"""


@filter.command("todo")
async def custom_t2i_tmpl(self, event: AstrMessageEvent):
    options = {}  # 可选择传入渲染选项。
    url = await self.html_render(
        TMPL, {"items": ["吃饭", "睡觉", "玩原神"]}, options=options
    )  # 第二个参数是 Jinja2 的渲染数据
    yield event.image_result(url)
```

返回的结果:

![image](https://files.astrbot.app/docs/source/images/plugin/fcc2dcb472a91b12899f617477adc5c7.png)

这只是一个简单的例子。得益于 HTML 和 DOM 渲染器的强大性，你可以进行更复杂和更美观的的设计。除此之外，Jinja2 支持循环、条件等语法以适应列表、字典等数据结构。你可以从网上了解更多关于 Jinja2 的知识。

**图片渲染选项（`options`）**：

`html_render()` 内部会把传入的 `options` 合并到默认配置 `{"full_page": True, "type": "jpeg", "quality": 40}` 上。注意以下两点：

- **生成 PNG 时务必同时传 `"quality": None`**：因为默认含 `"quality": 40`，若只传 `{"type": "png"}`，Playwright 会拒绝带 `quality` 参数的 PNG 截图请求。
- **`html_render()` 没有本地渲染回退**：所有远程端点均不可用时会直接抛出 `RuntimeError`。

```python
img = await self.html_render(
    TMPL,
    {"items": ["A", "B"]},
    options={
        "type": "png",
        "quality": None,
        "omit_background": True,
        "full_page": False,
        "clip": {"x": 0, "y": 0, "width": 800, "height": 600},
    },
    umo=event.unified_msg_origin,
)
```

其他常用选项参考 Playwright 的 [screenshot](https://playwright.dev/python/docs/api/class-page#page-screenshot) API：

- `timeout` (`float`, optional): 截图超时时间（毫秒）。
- `type` (`Literal["jpeg", "png"]`, optional): 截图图片类型，默认 `"jpeg"`。
- `quality` (`int | None`, optional): 截图质量（0–100），仅适用于 JPEG；切换为 `"png"` 时传 `None`。
- `omit_background` (`bool`, optional): 是否隐藏默认白色背景以截取透明 PNG。
- `full_page` (`bool`, optional): 是否截取整个页面，默认 `True`。
- `clip` (`dict`, optional): 截图裁切区域，必须包含 4 个键：`{"x": float, "y": float, "width": float, "height": float}`。
- `animations` (`Literal["allow", "disabled"]`, optional): 是否允许播放 CSS 动画。
- `caret` (`Literal["hide", "initial"]`, optional): 截图时是否隐藏光标，默认 `"hide"`。
- `scale` (`Literal["css", "device"]`, optional): 页面缩放模式。
