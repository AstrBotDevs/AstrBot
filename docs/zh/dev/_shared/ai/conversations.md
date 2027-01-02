<!-- #region intro -->
**会话地址（UMO）** 标识消息来自哪个会话。一个会话可以有多段对话，每段都有自己的**对话 ID（CID）** 和历史记录。切换对话后，UMO 可以保持不变。

需要等待用户的下一条消息时，请看[会话控制器](../session-control.md)。需要带着已有历史继续作答时，可以直接[运行会话 Agent](./agent.md#run-session-agent)。

## 查询当前对话 {#current-conversation}

`/chatstats` 读取 `token_usage`，即最近一次模型请求返回的 Token 用量。值为 `0` 时，用量可能未知。
<!-- #endregion intro -->

<!-- #region append -->
## 追加一条记录 {#append-record}

用户确认偏好后，可以在有 `event` 参数的异步处理器中追加一条用户消息。这条记录会进入后续对话上下文。会话 Agent 已经保存的内容无需再次写入。

| 要保存的内容 | 使用的方法 |
| --- | --- |
| 一个用户消息和对应的助手回复 | `add_message_pair()` |
| 一条用户消息 | `append_message()` |
| 插件业务事件，如行程已保存 | `append_plugin_event()` |
<!-- #endregion append -->

<!-- #region manage -->
## 管理对话 {#manage-conversations}

通过 `self.context.conversations` 操作对话。在下面的调用中，`origin` 表示 UMO 字符串。

| 操作 | 方法 |
| --- | --- |
| 列出会话下的对话 | `get_conversations(unified_msg_origin=origin)` |
| 新建并选中对话 | `new_conversation(origin)`，返回新 ID |
| 切换到已有对话 | `switch_conversation(origin, cid)` |
| 从指定事件创建分支 | `fork_conversation(origin, source_event_id)`，返回新 ID，保留当前选择 |

无需对话历史的可变状态可以放入[插件 KV 存储](../storage.md)。按对话区分时，将 `cid` 放入键名。
<!-- #endregion manage -->
