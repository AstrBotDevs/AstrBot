# Sessions and conversations

<!--@include: ../../../_shared/ai/conversations.md#intro-->

Request read access in the [example plugin](../ai.md) manifest, `metadata.yaml`.

```yaml
capabilities:
  required:
    - id: conversation.read
```

Replace `main.py` with the following code. Send `/chatstats` in a chat with some history to check the current conversation's token usage.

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
            return "No conversation selected."
        chat = await chats.get_conversation(
            unified_msg_origin=origin,
            conversation_id=cid,
        )
        if chat is None:
            return "Conversation not found."
        return f"Tokens in the latest request: {chat.token_usage}"
```

The conversation service expects a string for `unified_msg_origin`. When no conversation is selected, `get_current_conversation_id()` returns `None`. A conversation could disappear between calls, so check the result of `get_conversation()` as well.

### Read conversation history {#history}

`get_conversation()` returns conversation metadata. To read history events, call `get_events()` before the final `return` above. The first page contains the latest events, ordered by increasing sequence number.

```python
page = await chats.get_events(cid, limit=20, unified_msg_origin=origin)
for item in page.events:
    self.logger.info("Event %s: %s", item.seq, item.type)
if page.has_more:
    older = await chats.get_events(
        cid, before=page.next_cursor, limit=20, unified_msg_origin=origin
    )
```

Set `limit` between 1 and 100. Use `before` for older events or `after` for newer ones. Supply only one cursor per request.

<!--@include: ../../../_shared/ai/conversations.md#append-->

Writes require `conversation.write`. Since this example reads the current ID first, include both `conversation.read` and `conversation.write` in `capabilities.required`.

```python
chats = self.context.conversations
cid = await chats.get_current_conversation_id(unified_msg_origin=str(event.umo))
if cid is not None:
    await chats.append_message(content="I prefer traveling by train.", cid=cid)
```

<!--@include: ../../../_shared/ai/conversations.md#manage-->

Listing requires `conversation.read`. Creating, switching, and forking require `conversation.write`. Keep both grants for the following examples, since they read the current selection first.

### Create and switch conversations {#switch-conversation}

Try each snippet separately in an async handler with an `event: MessageEvent` parameter. These examples change the session’s active conversation, so run them when the user asks to start or switch conversations.

To open a temporary conversation, save the previous ID first. `new_conversation()` selects the new conversation immediately. Pass the saved ID to `switch_conversation()` to go back.

```python
chats = self.context.conversations
origin = str(event.umo)
previous = await chats.get_current_conversation_id(origin)
draft = await chats.new_conversation(origin, title="Glossary")
await chats.append_message(content="Explain HTTP in simple terms.", cid=draft)
if previous is not None:
    await chats.switch_conversation(origin, previous)
```

Switching back keeps the draft. Call `await chats.get_conversations(unified_msg_origin=origin)` to list conversations in the same session. Read `chat.cid` and `chat.title` on each result and only select conversations available to this session.

### Fork at a saved message {#fork-conversation}

To try a different answer with the same preceding context, fork at a saved message. Filter by `message.appended` to get the latest visible message.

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

Pass the history event’s `event_id` as `source_event_id`. The fork copies context up to that event. The last line selects the branch. Omit that line to stay in the original conversation.
