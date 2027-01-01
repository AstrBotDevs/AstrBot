<!-- #region start -->
纯文本可以直接套用默认模板。需要自定义字体、颜色或布局时，使用 HTML 和 Jinja2。先确认 AstrBot 主机已配置渲染服务。

> [!TIP]
> 为了方便开发，您可以使用 [AstrBot Text2Image Playground](https://t2i-playground.astrbot.app/) 在线可视化编辑和测试 HTML 模板。

<span id="生成欢迎卡片"></span>

## 生成欢迎卡片 {#card}

用以下代码替换[最小实例](./simple.md)的 `main.py` 并重载插件。发送 `/poster` 查看默认模板，发送 `/card` 获取一张带有自己昵称的卡片。
<!-- #endregion start -->

<!-- #region template -->
<span id="模板和资源管理"></span>

## 模板和资源管理 {#templates}

让插件提供固定的模板，通过 `data` 传入昵称等外部数据。用 `| e` 转义用户输入，避免把文本解析成 HTML 标签。
<!-- #endregion template -->

<!-- #region todo -->
## 用循环渲染列表 {#list}

将 `CARD` 替换为下面的模板，并把渲染数据改为 `{"items": ["吃饭", "睡觉", "玩原神"]}`，就能在同一张图片中展示多条待办事项。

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

![待办清单示例](https://files.astrbot.app/docs/source/images/plugin/fcc2dcb472a91b12899f617477adc5c7.png)

## 图片渲染选项 {#options}
<!-- #endregion todo -->

<!-- #region options -->
常用选项见下表。具体支持情况取决于渲染服务，参数格式可参考 [Playwright 截图 API](https://playwright.dev/python/docs/api/class-page#page-screenshot)。

| 选项 | 用途 |
| --- | --- |
| `timeout` | 截图超时时间 |
| `type`、`quality` | 输出 `png` 或 `jpeg`。只有 JPEG 支持质量设置 |
| `omit_background` | 隐藏默认背景，生成透明 PNG |
| `full_page`、`clip` | 截取整个页面，或指定裁切区域 |
| `animations`、`caret` | 动画用 `allow` 或 `disabled`，插入符用 `hide` 或 `initial` |
| `scale` | `css` 按 CSS 像素输出，`device` 按设备像素输出 |
<!-- #endregion options -->
