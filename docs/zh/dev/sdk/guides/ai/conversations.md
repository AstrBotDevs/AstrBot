# 会话与对话

<!--@include: ../../../_shared/ai/conversations.md#intro-->

在[示例插件](../ai.md)的 `metadata.yaml` 中申请读取权限。

```yaml
capabilities:
  required:
    - id: conversation.read
```

将 `main.py` 替换为以下代码。在已有聊天记录的会话里发送 `/chatstats`，查看当前对话的 Token 用量。

```python
from astrbot_plugin import MessageEvent, Star, on


class GlossaryPlugin(Star):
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
        return f"最近一次请求使用的 Token 数为 {chat.token_usage}。"
```

传给对话服务的 `unified_msg_origin` 是字符串。未选中对话时，`get_current_conversation_id()` 返回 `None`。拿到 ID 后，对话仍可能被删除，因此还要检查 `get_conversation()` 的结果。

### 读取历史记录 {#history}

`get_conversation()` 返回对话元数据。要读取历史事件，在上例的最后一个 `return` 前调用 `get_events()`。默认从最近的事件开始取，每页内按序号递增排列。

```python
page = await chats.get_events(cid, limit=20, unified_msg_origin=origin)
for item in page.events:
    self.logger.info("Event %s: %s", item.seq, item.type)
if page.has_more:
    older = await chats.get_events(
        cid, before=page.next_cursor, limit=20, unified_msg_origin=origin
    )
```

`limit` 的取值范围是 1 到 100。使用 `before` 读取较早的事件，或使用 `after` 读取较新的事件，两者不能同时指定。

<!--@include: ../../../_shared/ai/conversations.md#append-->

写入需要 `conversation.write`。以下示例先查询再写入，请在 `capabilities.required` 中同时保留 `conversation.read` 和 `conversation.write`。

```python
chats = self.context.conversations
cid = await chats.get_current_conversation_id(unified_msg_origin=str(event.umo))
if cid is not None:
    await chats.append_message(content="我更喜欢坐火车。", cid=cid)
```

<!--@include: ../../../_shared/ai/conversations.md#manage-->

查询列表需要 `conversation.read`，新建、切换和分支需要 `conversation.write`。下面两个示例都会先读取当前对话，记得保留这两项权限。

### 新建对话和切换对话 {#switch-conversation}

下面两个片段分别放在带有 `event: MessageEvent` 的异步处理器中。它们会改变会话当前选中的对话，适合在用户明确要求新建或切换时执行。

如果你想临时开一段新对话，可以先记住原来的 ID。`new_conversation()` 创建后会直接选中新对话。要回到原来的对话，再用保存的 ID 调用 `switch_conversation()`。

```python
chats = self.context.conversations
origin = str(event.umo)
previous = await chats.get_current_conversation_id(origin)
draft = await chats.new_conversation(origin, title="Glossary")
await chats.append_message(content="Explain HTTP in simple terms.", cid=draft)
if previous is not None:
    await chats.switch_conversation(origin, previous)
```

切换后草稿仍会保留。用 `await chats.get_conversations(unified_msg_origin=origin)` 列出同一会话中的对话，从返回结果中读取 `chat.cid` 和 `chat.title`。只使用当前会话有权访问的对话 ID。

### 从已有消息创建分支 {#fork-conversation}

如果想保留之前的上下文，再尝试另一种回答，可以从一条已保存的消息创建分支。下面用 `message.appended` 筛选最近一条可见消息。

```python
chats = self.context.conversations
origin = str(event.umo)
cid = await chats.get_current_conversation_id(origin)
if cid is not None:
    page = await chats.get_events(
        cid, event_type="message.appended", limit=1, unified_msg_origin=origin
    )
    if page.events:
        branch = await chats.fork_conversation(
            origin, source_event_id=page.events[0].event_id
        )
        await chats.switch_conversation(origin, branch)
```

`source_event_id` 需要的是历史事件的 `event_id`。`fork_conversation()` 只复制到该事件为止的上下文。最后一行才会选中分支，省略它就能继续使用原对话。
