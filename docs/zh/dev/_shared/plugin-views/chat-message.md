<!-- #region card -->
消息交互组件在 ChatUI 消息中嵌入 HTML 视图。用户操作组件时，插件可以直接更新原消息中的视图。

<script setup>
import ReadingViewDemo from "../../../../../.vitepress/theme/components/ReadingViewDemo.vue"
</script>

<ReadingViewDemo lang="zh" />

下载 [In-Process 版阅读清单示例插件](/examples/astrbot_plugin_reading_view.zip)，在 ChatUI 发送 `/reading` 即可使用真实卡片；也可以让模型调用 `open_reading_list`。下面用更小的计数器示例说明注册和回调。

<span id="声明操作"></span>

## 注册并创建组件

从[最小实例](../simple.md)开始，在插件目录下添加视图文件。

```text
astrbot_plugin_hello/
├── metadata.yaml
├── main.py
└── views/
    └── counter/
        ├── index.html
        └── app.js
```

在 `metadata.yaml` 中添加：

```yaml
views:
  - name: counter
    target: chat_message
    title: Counter
    version: 1
    actions: ["counter:increment"]
```

操作名必须与 Python 装饰器和前端提交的名称一致。加载时，AstrBot 会检查视图入口文件及操作处理器。

## 创建和更新卡片
<!-- #endregion card -->

<!-- #region frontend -->
指定 `name` 会创建新卡片，必须提供非空的 `text` 作为不支持卡片或加载失败时的回退文本。在操作回调里省略 `name` 则用新的 `data` 完整替换当前快照。`view.data` 由宿主读取，客户端只提交增量 `amount`，插件将它限制为 1 到 10 的整数。

<span id="在前端提交操作"></span>

## 显示数据并提交操作 {#前端}

创建 `views/counter/index.html`。

```html
<!doctype html>
<html lang="en">
  <head><meta charset="utf-8"><title>Counter</title></head>
  <body>
    <output id="count"></output>
    <button id="increment" disabled>+1</button>
    <p id="error" role="alert"></p>
    <script type="module" src="./app.js"></script>
  </body>
</html>
```

将以下代码保存为 `views/counter/app.js`。订阅时会收到当前快照，后续更新也由订阅回调渲染。

```js
const bridge = window.AstrBotPluginView
const button = document.querySelector("#increment")
const error = document.querySelector("#error")

await bridge.ready()
bridge.view.subscribe(({ data }) => {
  document.querySelector("#count").textContent = String(data.count)
})
bridge.onContext(({ locale }) => { document.documentElement.lang = locale })
button.disabled = false
button.onclick = async () => {
  button.disabled = true
  error.textContent = ""
  try {
    await bridge.view.action("counter:increment", { amount: 1 })
  } catch (err) {
    error.textContent = err.message
  } finally {
    button.disabled = false
  }
}
```

重载插件，发送 `/counter` 并点击两次 **+1**。原卡片应显示 `2`，再发一次命令会得到一张从 `0` 开始的新卡片。

两种宿主注入同一份 [Bridge](./bridge.md)。`bridge.ready()` 等待上下文就绪；`bridge.view.subscribe()` 立即提供初始快照，并在快照更新时通知，返回取消订阅函数。主题、语言统一通过 `bridge.onContext()` 监听。`bridge.view.action()` 只能调用当前 view 声明的动作，自动携带实例、revision 和交互 ID。返回的 Promise 在回调结束、状态提交后完成；有模型回答时，回答继续进入聊天流，无需等待生成结束。错误对象包含 `message`，部分错误还有 `code`。

bridge 自动注入 `--astrbot-color-*` CSS tokens 并更新 `data-theme`，完整列表见[跟随用户配色](./bridge.md#跟随用户配色)。主题变化不会触发聊天生成或改变卡片 revision。

```css
body { color: var(--astrbot-color-text); background: transparent; }
button { color: var(--astrbot-color-primary); border-color: var(--astrbot-color-border); }
```

可使用打包后的 Vue 或 React，但资源应采用相对路径，不依赖父窗口 DOM、登录凭据、通用管理 API 或 iframe 的本地存储。

## 交互数据与回复

`event.get_ui_interaction()` 返回 `UIInteraction`；普通事件和按钮事件返回 `None`。

| 字段 | 含义 |
| --- | --- |
| `action_id` | 业务动作名，例如 `counter:increment` |
| `interaction_id` | 本次操作的标识，同请求重试时保持不变 |
| `data` | 用户本次提交的参数，需要插件校验 |
| `source_message_id` | 来源消息 ID；消息尚未落盘时可能为空 |
| `view.id` / `view.name` | 卡片实例 ID 与注册名称 |
| `view.version` | 卡片契约版本 |
| `view.revision` | 当前数据的修订号 |
| `view.data` | 后端读取的已保存快照，不由本次客户端请求提供 |

请将 `view.data` 当作只读快照，保留的字段也要随更新一并返回。状态数据最大 1 MiB，操作参数最大 64 KiB，都需要能够序列化为 JSON。
<!-- #endregion frontend -->

<!-- #region history -->
## 历史、并发与限制

- 主聊天、独立聊天和 thread 使用同一渲染组件。重开消息读取已保存的数据，不重跑命令、tool 或回调。
- 卡片实例绑定到第一条保存它的消息，发到其他会话时显示文字回退。AstrBot 备份会保存卡片状态和操作回执。
- `version` 表示数据和动作契约，兼容样式修改不用递增；不兼容升级后，旧卡片回退到文字，不自动迁移。`revision` 在成功更新数据后自动递增。
- 仅会话所有者可以操作，后端同时检查来源消息、插件状态、会话插件配置与动作白名单。插件仍须检查自己的业务权限。
- 同实例的后端操作串行保留执行权；旧 revision 返回 `REVISION_CONFLICT`，Bridge 先同步最新快照，再报告错误。
- 已完成的相同请求返回已记录结果；相同 ID 携带不同输入会被拒绝。新点击是新操作，外部副作用应使用 `interaction_id` 做业务幂等。
- 断线或进程中断后，不自动重跑未知结果的动作。第一版不提供后台任务推送、旧前端 bundle 归档、执行中动作的自动恢复或跨平台按钮接入。模型生成沿用现有运行管理，不承诺进程重启后自动重新生成。
- 删除会话会清理对应卡片与交互记录；删除或改写来源消息后，该卡片不再可操作。

HTTP 接口使用 `chat` scope：`GET /api/v1/chat/views/{view_id}` 获取快照，`POST .../actions` 提交操作，`GET .../actions/{interaction_id}` 查询已接受操作。插件前端应使用 Bridge，不自行构造登录请求。
<!-- #endregion history -->
