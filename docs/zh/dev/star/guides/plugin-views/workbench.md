# 工作台页面

> [!NOTE]
> 目前仅支持 AstrBot ChatUI。

使用 `target="chat_workbench"` 在 ChatUI 右侧展示界面。文件预览可以由消息或工具打开；笔记、会话分析等常驻页面可以从工作台「＋」入口打开。

![上下文用量常驻工作台：当前会话的 token 估算及来源分布](/images/plugin-views/context-workbench.jpg)

下载[上下文用量示例插件](/examples/astrbot_plugin_context_workbench.zip)。安装后，打开 ChatUI 会话，点击工作台「＋」，在「新工作台」中选择「上下文用量」，无需工具调用。页面从 bridge context 获取当前 `sessionId`，展示系统指令、工具定义、对话和工具结果的 token 估算。

发送一条消息后点击「刷新」，可以查看最近请求的完整来源分布；未观测过请求的来源显示为未知。数值是估算，不代表模型实际计费 token。常驻页面的注册方式见[添加常驻入口](#注册常驻页面)。

## 从消息或工具打开

注册 `preview` 视图，让工具返回 `event.view_result()`。`title` 是标签标题，消息中会保留重新打开的入口。线程面板没有工作台，会将视图显示在消息中。

在 `metadata.yaml` 中添加：

```yaml
views:
  - name: preview
    target: chat_workbench
    title: Preview
```

`main.py`：

```python
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Star

class PreviewPlugin(Star):
    @filter.llm_tool(name="open_preview")
    async def open_preview(self, event: AstrMessageEvent):
        """Open a preview in the workbench.

        Args:
            event: Incoming tool event.

        Returns:
            A view and a text result for the model.
        """
        return event.view_result(
            name="preview",
            title="Notes",
            data={"content": "Notes to review."},
            text="Opened notes in the workbench.",
        )
```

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

## 注册常驻页面

在 metadata 中使用 `chat_workbench_with_launcher`，视图便可以从「＋」入口打开，也仍然可以通过 `event.view_result()` 由插件主动打开：

```yaml
views:
  - name: context
    target: chat_workbench_with_launcher
    title: 上下文用量
    description: 查看当前会话的上下文分布
```

创建入口文件后重载插件。在 ChatUI 工作台点击「＋」，选择 **上下文用量**。从入口打开的同一个视图在每个会话中只保留一个标签。

交互能力取决于打开方式。消息或工具创建的实例带有 `context.view`，可以使用 `view.subscribe/action`；打开本身不触发 action，纯预览不需要声明 `actions`。从「＋」打开的实例没有消息快照，使用插件 Web API、文件传输和 SSE，并收到当前 `sessionId`。同一个页面可检查 `context.view`，分别处理这两种模式。

`sessionId` 在未打开会话时为 `null`。切换会话会恢复对应会话的页面和 context。

> [!WARNING]
> **常驻工作台请务必通过 `onContext()` 获取 `sessionId` 并调用 `bridge.chat.*`**：由于脚本内联初始化上下文的缘故，`await bridge.ready()` 可能在父页面 `postMessage` 到达之前提前以 `target: "plugin_page"` 且 `sessionId: undefined` 解析。请等待 `onContext()` 收到 `ctx.target === "chat_workbench_with_launcher"` 后再读取 `ctx.sessionId` 或调用 `bridge.chat.fill()` / `send()`：

```javascript
const bridge = window.AstrBotPluginView;
await bridge.ready();
bridge.onContext((ctx) => {
  if (ctx.target !== "chat_workbench_with_launcher") return;
  if (ctx.sessionId) {
    bridge.apiGet("usage", { session_id: ctx.sessionId });
  }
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
