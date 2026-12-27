# 消息交互组件

在 ChatUI 发送 `/counter` 创建一张计数卡片。每次点击 **+1**，插件读取保存的计数，在原卡片上更新结果。

## 声明操作

沿用[最小实例](../simple.md)的 `main:Main` 入口，把以下内容加入 `metadata.yaml`。操作名必须与 Python 装饰器和前端调用一致。加载时，宿主会检查视图入口文件及已声明操作对应的处理器。

```yaml
views:
  - name: counter
    target: chat_message
    actions:
      - "counter:increment"
```

## 创建和更新卡片

用以下代码替换 `main.py`。命令和本插件的视图操作处理器都无需申请额外权限。

```python
from astrbot_plugin import MessageEvent, Star, on


class Main(Star):
    @on.command("counter")
    async def counter(self, event: MessageEvent):
        return event.view_result(
            name="counter", data={"count": 0}, text="Count: 0"
        )

    @on.ui_action("counter:increment")
    async def increment(self, event: MessageEvent):
        action = event.get_ui_interaction()
        if action is None or action.view.name != "counter":
            return
        count = action.view.data.get("count")
        if type(count) is int:
            return event.view_result(data={"count": count + 1})
```

- 创建时提供 `name` 和非空的 `text`。不支持交互组件的平台会显示回退文本。
- 在操作回调里省略 `name`，只传 `data`。这会替换当前卡片的完整数据，需要保留的字段也要一并返回。`data` 必须是 JSON 对象，编码后最多 1 MiB。
- `action.view.data` 是宿主保存的快照。`action.data` 来自客户端，使用前先校验参数和用户权限。这里每次固定加一，因此无需客户端传入计数或增量。

## 在前端提交操作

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
button.disabled = false
button.onclick = async () => {
  button.disabled = true
  error.textContent = ""
  try {
    await bridge.view.action("counter:increment")
  } catch (err) {
    error.textContent = err.message
  } finally {
    button.disabled = false
  }
}
```

重载插件，发送 `/counter` 并点击两次 **+1**。原卡片应显示 `2`，再发一次命令会得到一张从 `0` 开始的新卡片。

如果操作还会创建订单等外部记录，请用 `action.interaction_id` 做幂等校验。每次新的点击都会产生新的操作 ID。
