<!-- #region page -->
独立插件页面通过 WebUI 侧栏打开。页面可以调用插件的 Web API，也可以只展示静态内容。

## 创建视图文件 {#目录结构}

将页面资源放在 `views/status/` 下。视图名只能包含英文字母、数字、下划线和连字符。AstrBot 在加载插件时扫描 `views/<view_name>/index.html`，将有入口文件但未在 `metadata.yaml` 中声明的视图注册为独立页面。新增、删除或重命名页面后，请重载插件。

从[最小实例](../simple.md)开始，在插件目录中添加 `views/status/`。

```text
astrbot_plugin_hello/
├─ metadata.yaml
├─ main.py
└─ views/
   └─ status/
      ├─ index.html
      └─ app.js
```

`view_name` 应使用简单目录名，例如 `settings`、`status`。不要使用空目录名、`.`、`..`、以 `.` 开头的目录名，或包含 `/`、`\` 的名称。

用户可以在 WebUI 的插件页点击插件卡片进入插件详情页，然后打开插件声明的可视化视图。

声明中的 `target` 默认为 `plugin_page`；这个 target 不使用 `event.view_result()`，也不声明 `actions`。

<span id="声明页面和权限"></span>

## 注册页面与接口 {#注册页面}

在 [`metadata.yaml`](../plugin-metadata.md#views) 顶层添加 `views` 声明。

```yaml
views:
  - name: status
    target: plugin_page
    title: Status
```

`name` 对应 `views/` 下的目录名。WebUI 侧栏会优先使用[本地化视图标题](./bridge.md#视图元数据与国际化)，其次使用 `views[].title`。两者都没有时，即使页面仍可自动发现，侧栏也会显示目录名，例如 `status`。插件的 `display_name` 是插件本身的展示名。

侧栏可以按插件分组，也可以不分组平铺。分组时每个插件是一组，组内按 `pages` 顺序列出它的全部视图；不分组时按插件顺序平铺列出所有插件的全部视图，同一个视图标题在多个插件间重复时，会在标题后补上插件展示名，例如 `设置 (表情包管理器)`。插件展示名也重复时，会再补上视图目录名和插件 id，保证每条入口都能区分。

`icon` 可省略。它是相对于插件根目录的 PNG、WebP 或 SVG 文件路径。图标应随插件一起发布，例如放在视图的 `index.html` 旁边。多个视图可以引用同一张图。侧栏会优先显示页面图标，缺失或加载失败时依次回退到插件根目录的 `logo.png` 和默认拼图。按插件分组时，组标题使用插件 Logo，缺失或加载失败时显示默认拼图。SVG 请使用自包含的图片资源。

例如，将图标放在 `views/status/icon.svg` 后，可以添加与 `title` 同级的字段 `icon: views/status/icon.svg`。

### 注册接口
<!-- #endregion page -->

<!-- #region frontend -->
<span id="添加前端"></span>

## 调用接口 {#前端}

创建 `views/status/index.html`，通过相对路径加载模块脚本。

```html
<!doctype html>
<html lang="en">
  <head><meta charset="utf-8"><title>Status</title></head>
  <body>
    <button id="ping" disabled>Ping</button>
    <pre id="result"></pre>
    <script type="module" src="./app.js"></script>
  </body>
</html>
```

在 `views/status/app.js` 中等待 [Bridge](./bridge.md) 就绪。前端只传入 `ping`，由 WebUI 补全插件名。

```js
const bridge = window.AstrBotPluginView
const button = document.querySelector("#ping")
const result = document.querySelector("#result")

await bridge.ready()
button.disabled = false
button.onclick = async () => {
  button.disabled = true
  try {
    const reply = await bridge.apiGet("ping", { limit: 20 })
    result.textContent = JSON.stringify(reply, null, 2)
  } catch (error) {
    result.textContent = error.message
  } finally {
    button.disabled = false
  }
}
```

重载插件，在 WebUI 的插件详情页打开 **Status** 并点击 **Ping**。响应中应包含 `"message": "pong"` 和 `"limit": 20`。若请求找不到路由，请检查 [Web API 的路径规则](./web-api.md)。

## 应用示例

![Meme Manager 的独立表情包管理页面](/images/plugin-views/meme-manager.jpg)

[Meme Manager](https://github.com/anka-afk/astrbot_plugin_meme_manager) 将表情包浏览、分类和管理放在独立页面中。安装插件后，从 WebUI 的「扩展功能 → 表情包管理器」打开。页面通过插件 Web API 读写数据，不需要先创建聊天消息。
<!-- #endregion frontend -->
