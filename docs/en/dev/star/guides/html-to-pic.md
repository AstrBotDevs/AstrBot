
# Text to Image

> [!TIP]
> For easier development, you can use the [AstrBot Text2Image Playground](https://t2i-playground.astrbot.app/) for online visual editing and testing of HTML templates.

## Basic Usage

AstrBot supports rendering text into images.

```python
@filter.command("image")  # Register an /image command that accepts a text parameter.
async def on_image(self, event: AstrMessageEvent, text: str):
    # Pass umo to honor the session profile's t2i template and render endpoint (>= v4.29.0).
    # Built-in template_name values: "base" | "astrbot_powershell" | "astrbot_vitepress" (no .html suffix).
    url_or_path = await self.text_to_image(
        text,
        template_name="astrbot_vitepress",
        umo=event.unified_msg_origin,
    )
    # Pass directly to event.image_result() so both remote URLs and local fallback paths work.
    yield event.image_result(url_or_path)
```

> [!TIP]
> - If the remote rendering endpoint fails, `text_to_image(..., return_url=True)` automatically falls back to local rendering and returns a **local file path** rather than a URL. Always pass the return value to `event.image_result()` rather than `Comp.Image.fromURL()`.
> - For lower-level control, use `self.context.html_renderer` (note that `render_t2i()` / `render_custom_template()` default to `return_url=False`, opposite of `Star` methods; avoid the deprecated `astrbot.api.html_renderer`).

![image](https://files.astrbot.app/docs/source/images/plugin/image-3.png)

## Customization (HTML-Based)

If you find the default rendered images insufficiently aesthetic, you can use custom HTML templates to render images.

AstrBot supports rendering text-to-image templates using `HTML + Jinja2`.

```py{7}
# Custom Jinja2 template with CSS support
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
    options = {}  # Optionally pass rendering options.
    url = await self.html_render(
        TMPL, {"items": ["Eat", "Sleep", "Play Genshin"]}, options=options
    )  # The second parameter is the data for Jinja2 rendering
    yield event.image_result(url)
```

The result:

![image](https://files.astrbot.app/docs/source/images/plugin/fcc2dcb472a91b12899f617477adc5c7.png)

This is just a simple example. Thanks to the powerful capabilities of HTML and DOM renderers, you can create more complex and visually appealing designs. Additionally, Jinja2 supports syntax for loops, conditionals, and more to accommodate data structures like lists and dictionaries. You can learn more about Jinja2 online.

**Image Rendering Options (`options`)**:

`html_render()` merges your `options` dictionary over the defaults `{"full_page": True, "type": "jpeg", "quality": 40}`. Keep two details in mind:

- **Always pass `"quality": None` when using `"type": "png"`**: Because `"quality": 40` is inherited from the defaults, passing only `{"type": "png"}` causes Playwright to reject the screenshot request.
- **`html_render()` has no local fallback**: If all configured rendering endpoints fail, it raises `RuntimeError`.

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

Other supported options follow Playwright's [screenshot](https://playwright.dev/python/docs/api/class-page#page-screenshot) API:

- `timeout` (`float`, optional): Screenshot timeout duration (ms).
- `type` (`Literal["jpeg", "png"]`, optional): Output image format (defaults to `"jpeg"`).
- `quality` (`int | None`, optional): JPEG quality (0–100); pass `None` when `type="png"`.
- `omit_background` (`bool`, optional): Hide default white background for transparent PNGs.
- `full_page` (`bool`, optional): Capture the full scrollable page (defaults to `True`).
- `clip` (`dict`, optional): Crop rectangle requiring all four keys: `{"x": float, "y": float, "width": float, "height": float}`.
- `animations` (`Literal["allow", "disabled"]`, optional): Whether to allow CSS animations.
- `caret` (`Literal["hide", "initial"]`, optional): Hide text cursor during screenshot (defaults to `"hide"`).
- `scale` (`Literal["css", "device"]`, optional): Page scaling mode.
