<!-- #region intro -->
监听器适合处理用户自然发来的消息。比如，你希望机器人在私聊里收到 `ping` 就回复 `Pong!`，用户不用记住指令前缀。

## 监听普通消息 {#messages}

我们继续使用[最小实例](./simple.md)里的 `HelloPlugin`。如果想同时保留原来的 `/hello` 指令，把下面的 `ping` 方法加到原来的类里，再补上文件顶部的导入即可。
<!-- #endregion intro -->

<!-- #region filters -->
重载插件后，在私聊中发送 `ping`，你应该能收到 `Pong!`。再试试 `ping123` 或者在群里发送 `ping`，这两种情况都不会触发这个监听器。

## 筛选消息 {#filters}

上面的例子有两个条件。消息来自私聊，并且去掉首尾空白后，整段文字正好是 `ping`。正则表达式默认在文本中搜索，`^` 和 `$` 用来限定开头和结尾。
<!-- #endregion filters -->

<!-- #region combine -->
## 组合多个条件 {#combine}

假设你只想响应来自 Telegram 或 Discord 群聊的 `ping`。把下面的方法放进插件类里，就可以在同一个监听器中组合消息类型、平台和正则表达式。

不同条件必须同时满足。同一个条件允许多个值时，匹配其中任意一个即可。平台类型和平台实例 ID 的区别见[平台和插件信息](./other.md#platform)。
<!-- #endregion combine -->

<!-- #region interaction -->
## 处理按钮和视图操作 {#interactions}

用户点击按钮时，平台可能发回一个操作 ID。请按交互类型选择对应的入口。

- [普通消息按钮](./send-message.md#buttons)回传按钮操作和数据。
- [消息交互组件](./plugin-views/chat-message.md)回传视图声明的操作。
- 如果你只关心某条指令之后的下一条回复，可以在指令中[等待用户回复](./session-control.md)。

同一条消息也可能匹配其他监听器或指令。要调整处理顺序，或让当前插件回复后结束处理，请看[优先级与事件传播](./listen-message-event.md#priority)。
<!-- #endregion interaction -->
