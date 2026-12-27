# 工作台页面

在 ChatUI 工作台里打开一个 **Notes** 标签页。用户可以从消息查看插件发送的笔记，也可以从工作台「＋」打开页面查看当前会话 ID。

## 注册双入口页面 {#launcher}

在[最小实例](../simple.md)的 `metadata.yaml` 顶层添加以下声明。如果只允许从消息打开，将 `target` 改为 `chat_workbench` 即可。

```yaml
views:
  - name: notes
    target: chat_workbench_with_launcher
    title: Notes
```

## 从命令打开笔记

在 `main.py` 中返回一个带名称的视图。`title` 用作标签标题，`text` 用作回退文本。

```python
from astrbot_plugin import MessageEvent, Star, on


class Main(Star):
    @on.command("notes")
    async def notes(self, event: MessageEvent):
        return event.view_result(
            name="notes",
            title="Notes",
            data={"content": "Review the draft."},
            text="Notes: Review the draft.",
        )
```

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

消息创建的视图用 [`view.action`](./chat-message.md) 提交操作。从「＋」打开的视图可以调用 [Web API](./web-api.md)，还可以在用户点击按钮时调用 `bridge.chat.fill(text)` 填入草稿，或 `bridge.chat.send(text)` 直接发送。读取会话数据时，后端要根据登录身份核验归属，不能仅凭前端传来的会话 ID 放行。
