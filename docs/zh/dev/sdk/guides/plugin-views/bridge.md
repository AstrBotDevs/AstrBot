# 共享 Bridge API

WebUI 会向视图的 iframe 注入 `window.AstrBotPluginView`。这个 JavaScript 对象负责与宿主交换数据。插件的 Python 包 `astrbot_plugin` 在 Runner 中运行。

## 可用能力 {#capabilities}

| 操作 | 独立页面 | 消息卡片或消息打开的工作台 | 「＋」打开的工作台 |
| --- | --- | --- | --- |
| `ready`、`onContext`、`t`、主题色 | ✓ | ✓ | ✓ |
| `view.subscribe`、`view.action` | — | ✓ | — |
| `apiGet`、`apiPost`、文件传输、SSE | ✓ | — | ✓ |
| `chat.fill`、`chat.send` | — | — | ✓ |

如果收到 `UNSUPPORTED_CAPABILITY`，先看 `context.target` 和 `context.view`。有快照的实例使用[视图操作](./chat-message.md)，没有快照的独立页面和常驻工作台可以调用[插件 Web API](./web-api.md)。

## 初始化与语言切换 {#bridge-api}

建议在 `index.html` 中用 `<script type="module" src="./app.js"></script>` 加载脚本。在 `app.js` 里等待 `ready()`，再订阅上下文。

```js
const bridge = window.AstrBotPluginView
await bridge.ready()

const unsubscribe = bridge.onContext(({ pageTitle }) => {
  document.title = bridge.t("views.status.title", pageTitle)
})
```

`onContext` 会立即用当前上下文调用一次回调，之后每次变化也会通知。单页应用卸载组件时，调用返回的 `unsubscribe()`。`bridge.getLocale()` 读取 WebUI 语言，视图文案存放在[插件翻译资源](../plugin-i18n.md)中。

## 主题与资源 {#light-dark-theme}

宿主在根元素上设置 `data-theme` 和 CSS 变量。使用这些变量跟随浅色、深色和用户配色。

```css
body {
  color: var(--astrbot-color-text);
  background: var(--astrbot-color-background);
}
button {
  color: var(--astrbot-color-on-primary);
  background: var(--astrbot-color-primary);
}
```

脚本、图片和样式使用视图目录内的相对 URL。避免写死资源访问令牌、读取父页面 DOM 或自行拼接带登录凭据的请求。

## TypeScript 类型 {#typescript}

下载 [astrbot-plugin-view.d.ts](/types/astrbot-plugin-view.d.ts)，放进 TypeScript 项目包含的源码目录，即可获得方法和上下文的类型提示。无需额外安装 JavaScript 包。

::: details 查看接口签名

<<< ../../../../../public/types/astrbot-plugin-view.d.ts#bridge{ts}

:::
