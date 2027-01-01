<!-- #region intro -->
A **session address (UMO)** identifies the chat that a message came from. A session can contain several conversations, each with its own **conversation ID (CID)** and history. Switching conversations can leave the UMO unchanged.

To wait for a user’s next message, see [Session control](../session-control.md). To continue with the existing history, [run the session agent](./agent.md#run-session-agent).

## Find the current conversation {#current-conversation}

`/chatstats` reads `token_usage`, the token count reported by the latest model request. A value of `0` can mean usage is unknown.
<!-- #endregion intro -->

<!-- #region append -->
## Append a record {#append-record}

After the user confirms a preference, append a user message inside an async handler with an `event` argument. The note becomes part of future conversation context. Avoid appending an exchange that the session agent already recorded.

| Record | Method |
| --- | --- |
| A user message and its assistant reply | `add_message_pair()` |
| A single user message | `append_message()` |
| A plugin event, such as saving an itinerary | `append_plugin_event()` |
<!-- #endregion append -->

<!-- #region manage -->
## Manage conversations {#manage-conversations}

Use `self.context.conversations` to manage conversations. In these calls, `origin` is the UMO string.

| Task | Method |
| --- | --- |
| List conversations in the session | `get_conversations(unified_msg_origin=origin)` |
| Create and select a conversation | `new_conversation(origin)` returns the new ID |
| Switch to an existing conversation | `switch_conversation(origin, cid)` |
| Fork at an event | `fork_conversation(origin, source_event_id)` returns a new ID and keeps the current selection |

Use [plugin KV storage](../storage.md) for mutable state that needs no conversation history. Include `cid` in the key to keep it per conversation.
<!-- #endregion manage -->
