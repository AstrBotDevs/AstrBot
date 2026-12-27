# 插件可视化视图

给插件添加一个 HTML 界面，先考虑用户会从哪里打开它。打开方式决定视图如何与 Python 后端通信。

| 用户操作 | `views[].target` | 交互方式 |
| --- | --- | --- |
| 从 WebUI 打开[独立插件页面](/dev/sdk/guides/plugin-views/plugin-page.md) | `plugin_page` | [Web API](/dev/sdk/guides/plugin-views/web-api.md) |
| 在 ChatUI 消息中操作[交互组件](/dev/sdk/guides/plugin-views/chat-message.md) | `chat_message` | `@on.ui_action` |
| 从消息打开[工作台页面](/dev/sdk/guides/plugin-views/workbench.md) | `chat_workbench` | `@on.ui_action` |
| 从工作台「＋」或消息打开[同一页面](/dev/sdk/guides/plugin-views/workbench.md#launcher) | `chat_workbench_with_launcher` | 从「＋」打开用 Web API，从消息打开用视图操作 |

## 添加视图

从[最小实例](/dev/sdk/guides/simple.md)开始。在 `metadata.yaml` 顶层声明 `views`，每个视图都有一个入口文件 `views/<name>/index.html`。名称在插件内唯一，只使用英文字母、数字、下划线和连字符。新增、删除或重命名视图后重载插件。

打开[独立插件页面](/dev/sdk/guides/plugin-views/plugin-page.md)可以跟着示例完成一次前后端请求。如果你想让用户直接在消息里点按钮，先做一个[计数器](/dev/sdk/guides/plugin-views/chat-message.md)。两者都使用宿主注入的[共享 Bridge API](/dev/sdk/guides/plugin-views/bridge.md)，在普通浏览器标签页直接打开 HTML 无法测试这些接口。

只需要编辑插件选项时，可以直接使用[插件配置](/dev/sdk/guides/plugin-config.md)。
