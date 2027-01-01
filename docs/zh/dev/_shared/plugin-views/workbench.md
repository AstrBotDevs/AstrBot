<!-- #region notes -->
工作台页面支持两种入口。消息打开的页面可以读取消息关联的数据，从工作台「＋」打开的常驻页面可以调用插件 Web API。

<span id="注册常驻页面"></span>

## 注册双入口页面 {#launcher}

在[最小实例](../simple.md)的 `metadata.yaml` 顶层添加以下声明。如果只允许从消息打开，将 `target` 改为 `chat_workbench` 即可。

```yaml
views:
  - name: notes
    target: chat_workbench_with_launcher
    title: Notes
```

<span id="从消息或工具打开"></span>

## 从命令打开笔记

在 `main.py` 中返回一个带名称的视图。`title` 用作标签标题，`text` 用作回退文本。
<!-- #endregion notes -->

<!-- #region preview -->
注册 `preview` 视图，让工具返回 `event.view_result()`。`title` 是标签标题，消息中会保留重新打开的入口。线程面板没有工作台，会将视图显示在消息中。

以下示例单独运行，请用这段 `views` 替换上面的声明。

```yaml
views:
  - name: preview
    target: chat_workbench
    title: Preview
```

`main.py`：
<!-- #endregion preview -->

<!-- #region preview-ui -->
在 `views/preview/index.html` 和同目录的 `app.js` 中显示工具返回的数据：

```html
<!doctype html>
<html>
  <head><meta charset="utf-8" /><title>Notes</title></head>
  <body>
    <pre id="content"></pre>
    <script type="module" src="./app.js"></script>
  </body>
</html>
```

```javascript
const bridge = window.AstrBotPluginView;
await bridge.ready();
bridge.view.subscribe(({ data }) => {
  document.getElementById("content").textContent = data.content;
});
```

工具执行后，工作台显示 **Notes** 标签和正文。需要操作回调时，按[消息交互组件](./chat-message.md)声明 `actions`，并使用 `bridge.view.action()`。
<!-- #endregion preview-ui -->

<!-- #region frontend -->
## 区分打开方式

创建 `views/notes/index.html`。

```html
<!doctype html>
<html lang="en">
  <head><meta charset="utf-8"><title>Notes</title></head>
  <body>
    <pre id="content"></pre>
    <script type="module" src="./app.js"></script>
  </body>
</html>
```

以下是 `views/notes/app.js`。两个入口共用同一个 `target`，通过 `context.view` 判断是否有消息快照。

```js
const bridge = window.AstrBotPluginView
const context = await bridge.ready()
const content = document.querySelector("#content")

if (context.view) {
  bridge.view.subscribe(({ data }) => {
    content.textContent = data.content
  })
} else {
  bridge.onContext(({ sessionId }) => {
    content.textContent = sessionId ? "Session: " + sessionId : "No active session"
  })
}
```

重载插件，在 ChatUI 发送 `/notes`，工作台应显示 `Review the draft.`。再从「＋」选择 **Notes**，将看到当前会话 ID，未打开会话时 `sessionId` 为 `null`。

消息保留再次打开的入口。没有工作台的线程面板会在消息里显示视图。从「＋」打开时，每个会话只保留同一视图的一个标签页。

- 由消息或工具创建时，`context.view` 包含快照。纯预览只需要 `bridge.view.subscribe()`。要响应用户操作，请按[消息交互组件](./chat-message.md)声明 `actions` 并调用 `bridge.view.action()`。
- 从「＋」打开时，视图收到当前 `sessionId`，可以使用插件 Web API、文件传输和 SSE。

例如，后端提供了 `usage` 接口时，可以在从「＋」打开的视图里监听会话变化。

```javascript
const bridge = window.AstrBotPluginView;
await bridge.ready();
bridge.onContext(({ sessionId }) => {
  // Fetch session-specific aggregates from your authenticated plugin API.
  if (sessionId) bridge.apiGet("usage", { session_id: sessionId });
});
```

插件后端必须用 `request.username` 校验会话归属，不能把前端传入的 `sessionId` 当作授权。异步请求要避免旧会话的响应覆盖新会话。所有 target 继续共用主题 CSS tokens 和 `onContext()`。

## 从常驻视图填入或发送消息

仅 `chat_workbench_with_launcher` 常驻视图（没有 `context.view`）提供以下接口，通常绑定到用户点击操作：

```javascript
await bridge.chat.fill("请帮我修改这段文字。");
await bridge.chat.send("请总结我选中的内容。");
```

`fill` 将文字追加到当前草稿并聚焦聊天框；`send` 直接发到当前会话，保留已有草稿与暂存附件。没有打开会话、会话已经切换或正在生成时，发送会被拒绝。Promise 在发送请求被接受时完成，不等待 bot 回复完成。

如果插件允许 agent 编辑文档，应在插件后端记录用户提交时的选区和版本，让工具只接收选区 ID 与替换文字。不要依赖提示词要求 agent 保留全文。工具保存后可以通过插件 SSE 通知常驻视图重新读取，客户端仍需保护未保存的本地编辑。

## 本地偏好存储

每个用户的标签、选中项和展开/收起状态按会话保存在浏览器中。切换会话时恢复对应的工作台；刷新不会自动打开已关闭的标签。插件业务数据需要由插件后端持久化。

主题、文件传输和 SSE 接口见[共享 Bridge API](./bridge.md)，后端鉴权与数据访问见[后端 Web API](./web-api.md)。

## 应用示例

![上下文用量常驻工作台：当前会话的 token 估算及来源分布](/images/plugin-views/context-workbench.jpg)

下载 [In-Process 版上下文用量示例插件](/examples/astrbot_plugin_context_workbench.zip)。安装后，打开 ChatUI 会话，点击工作台「＋」，在「新工作台」中选择「上下文用量」，无需工具调用。页面从 bridge context 获取当前 `sessionId`，展示系统指令、工具定义、对话和工具结果的 token 估算。

发送一条消息后点击「刷新」，可以查看最近请求的完整来源分布；未观测过请求的来源显示为未知。数值是估算，不代表模型实际计费 token。常驻页面的注册方式见[添加常驻入口](#launcher)。
<!-- #endregion frontend -->
