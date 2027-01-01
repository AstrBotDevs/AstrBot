<!-- #region intro -->
Use a session waiter to accept follow-up messages for confirmations, questions or games. For model conversation history, see [sessions and conversations](./ai/conversations.md).

<span id="wait-for-the-original-sender-in-a-group"></span>

## Wait for the original sender in a group {#choose}

Replace `main.py` in the [minimal example](./simple.md) with the following code. Send `/choose` and reply with `tea` or `coffee` within 30 seconds. Only the original sender in the same chat can answer.
<!-- #endregion intro -->

<!-- #region match -->
## Match follow-up messages {#matching}

The default filter matches the unified message origin (UMO). In groups, any member sharing that UMO can answer. The example also checks the sender ID.

While the waiter is active, users can reply without mentioning the bot again or adding a wake prefix. Core still applies allowlist, session, rate-limit and content checks and preprocesses the message. Once a waiter consumes it, ordinary handlers and the Agent skip that message.
<!-- #endregion match -->

<!-- #region turns -->
## Continue or end the session {#turns}

For example, in a Chinese idiom chain game, allow another 60 seconds after each valid answer. End immediately when the user sends `exit`.

```txt
User: /idiom-chain
Bot: Please send an idiom
User: One horse takes the lead (一马当先)
Bot: Foresight (先见之明)
User: Keen observation (明察秋毫)
...
```
<!-- #endregion turns -->
