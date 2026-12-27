# Sessions and conversations

A **session address (UMO)** identifies the chat that a message came from. Read it from `event.umo`. A session can contain several conversations, each with its own **conversation ID (CID)** and history. Switching conversations can leave the UMO unchanged.

These examples use `get_current_conversation_id()`, introduced in [SDK #46](https://github.com/AstrBotDevs/astrbot-plugin-sdk/pull/46). If your Runner only provides the older `get_curr_conversation_id()` name, [update the SDK](https://astrbotdevs.github.io/astrbot-plugin-sdk/testing-guide/) and reload the plugin.

## Find the current conversation

Request read access in the [example plugin](../ai.md) manifest, `metadata.yaml`.

```yaml
capabilities:
  required:
    - id: conversation.read
```

Replace `main.py` with the following code. Send `/chatstats` in a chat with some history to check the current conversation's token usage.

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
            return "No conversation selected."
        chat = await chats.get_conversation(
            unified_msg_origin=origin,
            conversation_id=cid,
        )
        if chat is None:
            return "Conversation not found."
        return f"Tokens used in this conversation: {chat.token_usage}"
```

The conversation service expects a string for `unified_msg_origin`. When no conversation is selected, `get_current_conversation_id()` returns `None`. A conversation could disappear between calls, so check the result of `get_conversation()` as well.

`chat.history` holds the history string from the snapshot. To continue the conversation with this history, [run the session agent](./agent.md#run-session-agent).

## Append a record

Writes require `conversation.write`. Since this example reads the current ID first, include both `conversation.read` and `conversation.write` in `capabilities.required`.

In an async handler with an `event` argument, you can append a user message after the user confirms a preference.

```python
chats = self.context.conversations
cid = await chats.get_current_conversation_id(unified_msg_origin=str(event.umo))
if cid is not None:
    await chats.append_message(content="I prefer traveling by train.", cid=cid)
```

The note becomes part of the conversation context. If the session agent already handled a turn, AstrBot has recorded it. Avoid appending the same exchange again.

| Record | Method |
| --- | --- |
| A user message and its assistant reply | `add_message_pair()` |
| A single user message | `append_message()` |
| A plugin event, such as saving an itinerary | `append_plugin_event()` |

See the [conversation reference](https://astrbotdevs.github.io/astrbot-plugin-sdk/ref/conversations/) to create, switch, and fork conversations.
