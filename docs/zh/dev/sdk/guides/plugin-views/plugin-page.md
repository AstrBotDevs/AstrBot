# 独立插件页面

给插件添加一个 **Status** 页面。用户在 WebUI 打开它，点击 **Ping**，就能看到插件返回的 `pong`。

## 声明页面和权限

沿用[最小实例](../simple.md)的 `main:Main` 入口，把以下内容合并到 `metadata.yaml` 顶层。这个页面会请求 Python 后端，因此需要 `web.route`。只展示静态内容的独立页面无需申请这项权限。

```yaml
views:
  - name: status
    target: plugin_page
    title: Status
capabilities:
  required:
    - id: web.route
```

## 注册接口

在 `main.py` 的启动方法中注册 GET 路由。`self.context.plugin.name` 取自插件清单，和前端请求的插件名前缀一致。

```python
from astrbot_plugin import Star, lifecycle
from astrbot_plugin.web import WebRequest


class Main(Star):
    @lifecycle.startup
    async def start(self):
        @self.context.web.route(f"/{self.context.plugin.name}/ping")
        async def ping(request: WebRequest):
            return {"message": "pong", "user": request.username}
```

## 添加前端

在插件目录下创建 `views/status/index.html`，通过相对路径加载模块脚本。

```html
<!doctype html>
<html lang="en">
  <head><meta charset="utf-8"><title>Status</title></head>
  <body>
    <button id="ping" disabled>Ping</button>
    <output id="result"></output>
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
    const reply = await bridge.apiGet("ping")
    result.textContent = reply.message
  } catch (error) {
    result.textContent = error.message
  } finally {
    button.disabled = false
  }
}
```

重载插件、确认已授予权限，在 WebUI 的插件详情页打开 **Status** 并点击 **Ping**。若请求找不到路由，请检查 [Web API 的路径规则](./web-api.md)。
