# 会话与对话

**会话地址（UMO）** 标识消息来自哪个会话，处理器通过 `event.umo` 获取。一个会话下可以有多段对话，每段有自己的 **对话 ID（CID）** 和历史记录。切换当前对话后，UMO 可以保持不变。

这里使用 [SDK #46](https://github.com/AstrBotDevs/astrbot-plugin-sdk/pull/46) 引入的 `get_current_conversation_id()`。如果 Runner 只提供旧名称 `get_curr_conversation_id()`，请按[测试环境指南](https://astrbotdevs.github.io/astrbot-plugin-sdk/testing-guide/)更新 SDK 并重载插件。

## 查询当前对话

在[示例插件](../ai.md)的 `metadata.yaml` 中申请读取权限。

```yaml
capabilities:
  required:
    - id: conversation.read
```

将 `main.py` 替换为以下代码。在已有聊天记录的会话里发送 `/chatstats`，查看当前对话的 Token 用量。

```python
from astrbot_plugin import MessageEvent, Star, on


class Main(Star):
    @on.command("chatstats")
    async def chat_stats(self, event: MessageEvent) -> str:
        chats = self.context.conversations
        origin = str(event.umo)
        cid = await chats.get_current_conversation_id(
            unified_msg_origin=origin,
        )
        if cid is None:
            return "还没有选中对话。"
        chat = await chats.get_conversation(
            unified_msg_origin=origin,
            conversation_id=cid,
        )
        if chat is None:
            return "未找到这段对话。"
        return f"当前对话使用的 Token 数为 {chat.token_usage}。"
```

传给对话服务的 `unified_msg_origin` 是字符串。未选中对话时，`get_current_conversation_id()` 返回 `None`。拿到 ID 后，对话仍可能被删除，因此还要检查 `get_conversation()` 的结果。

`chat.history` 是快照中的历史字符串。需要基于这些历史继续聊天时，可以直接[运行会话 Agent](./agent.md#run-session-agent)。

## 追加一条记录

写入需要 `conversation.write`。以下示例先查询再写入，请在 `capabilities.required` 中同时保留 `conversation.read` 和 `conversation.write`。

在有 `event` 参数的异步处理器中，用户确认偏好后，可以把它作为一条用户消息追加到当前对话。

```python
chats = self.context.conversations
cid = await chats.get_current_conversation_id(unified_msg_origin=str(event.umo))
if cid is not None:
    await chats.append_message(content="我更喜欢坐火车。", cid=cid)
```

这条记录会进入对话上下文。若通过会话 Agent 完成了这一轮对话，AstrBot 已经记录了它，无需重复写入。

| 要保存的内容 | 使用的方法 |
| --- | --- |
| 一个用户消息和对应的助手回复 | `add_message_pair()` |
| 一条用户消息 | `append_message()` |
| 插件业务事件，如行程已保存 | `append_plugin_event()` |

参阅[对话管理参考](https://astrbotdevs.github.io/astrbot-plugin-sdk/ref/conversations/)，了解新建、切换和分支操作。
