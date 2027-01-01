<!-- #region start -->
Render plain text with the default template or use HTML and Jinja2 to control fonts, colors and layout. Make sure the AstrBot host has a working rendering service.

> [!TIP]
> For easier development, you can use the [AstrBot Text2Image Playground](https://t2i-playground.astrbot.app/) for online visual editing and testing of HTML templates.

<span id="make-a-welcome-card"></span>

## Make a welcome card {#card}

Replace `main.py` in the [minimal example](./simple.md) with this code and reload the plugin. Send `/poster` to see the default template or `/card` to get a card with your display name.
<!-- #endregion start -->

<!-- #region template -->
<span id="templates-and-asset-lifetime"></span>

## Templates and asset lifetime {#templates}

Keep the template in your plugin and pass external values such as display names through `data`. Escape user input with `| e` so the browser treats it as text.
<!-- #endregion template -->

<!-- #region todo -->
## Render a list with a loop {#list}

Replace `CARD` with this template and pass `{"items": ["Eat", "Sleep", "Play a game"]}` as the template data to display multiple tasks in one image.

```html
<div style="font-size: 32px;">
  <h1 style="color: black">Todo List</h1>
  <ul>
    {% for item in items %}
      <li>{{ item | e }}</li>
    {% endfor %}
  </ul>
</div>
```

![Example task list](https://files.astrbot.app/docs/source/images/plugin/fcc2dcb472a91b12899f617477adc5c7.png)

## Image rendering options {#options}
<!-- #endregion todo -->

<!-- #region options -->
The rendering service determines which options are available. For parameter formats, see the [Playwright screenshot API](https://playwright.dev/python/docs/api/class-page#page-screenshot).

| Option | Purpose |
| --- | --- |
| `timeout` | Screenshot timeout |
| `type`, `quality` | Choose `png` or `jpeg`. Quality applies to JPEG only |
| `omit_background` | Hide the default background for transparent PNGs |
| `full_page`, `clip` | Capture the whole page or crop to a specified region |
| `animations`, `caret` | Choose `allow` or `disabled` for animations and `hide` or `initial` for the caret |
| `scale` | Use `css` for CSS pixels or `device` for device pixels |
<!-- #endregion options -->
