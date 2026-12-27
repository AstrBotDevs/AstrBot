# Wait for a reply

Use `self.context.sessions.wait()` to receive a follow-up message in the same handler. This works well for short exchanges such as questions and confirmations. For model conversation history, see [sessions and conversations](./ai/conversations.md).

## Wait for the original sender in a group

Send `/choose` and the bot asks whether you want tea or coffee. Reply with `tea` or `coffee` within 30 seconds to see the result. `SenderSessionFilter()` matches both the chat and the sender, so another group member cannot answer for you.

Merge these permissions into `metadata.yaml` in the [minimal example](./simple.md), then replace `main.py`. Waiting for a message requires `message.wait`. The prompt sent by `session.ask()` also requires `message.send`.

```yaml
capabilities:
  required:
    - id: message.wait
    - id: message.send
```

```python
from astrbot_plugin import MessageEvent, SenderSessionFilter, Star, on


class Main(Star):
    @on.command("choose")
    async def choose(self, event: MessageEvent):
        async with self.context.sessions.wait(
            event, filter=SenderSessionFilter()
        ) as session:
            try:
                reply = await session.ask("Tea or coffee?", timeout=30)
            except TimeoutError:
                return event.plain_result("Time is up.")

        choice = reply.get_message_str().strip().casefold()
        if choice not in {"tea", "coffee"}:
            return event.plain_result("Please try /choose again.")
        return event.plain_result(f"You chose {choice}.")
```

Entering `async with` starts listening. Leaving the block releases the wait. The follow-up `reply` is a snapshot that you can read. Return the result through the original `event` because the snapshot cannot send an immediate reply.

## Receive the next message without prompting

If the user already knows what to send, call `session.next()` in an async command handler. Keep the `SenderSessionFilter` import above. This snippet only requires `message.wait`.

```python
async with self.context.sessions.wait(
    event, filter=SenderSessionFilter(), timeout=30
) as session:
    try:
        reply = await session.next()
    except TimeoutError:
        return event.plain_result("Time is up.")
return event.plain_result(f"Received: {reply.get_message_str()}")
```

- Omitting `filter` matches on `event.umo`, so other members of the same group can reply.
- The default timeout is 60 seconds per turn. Set a positive number of seconds on `wait` or override it for a single `next` or `ask` call. For more turns, repeat the call inside the same block.
- A message stops propagating after successful delivery to the waiter. Avoid overlapping waits on the same session key. Registering again from the same plugin replaces its previous wait. If another plugin holds that key, registration raises `Conflict`.

[Session filters and waits API reference](https://astrbotdevs.github.io/astrbot-plugin-sdk/ref/sessions/)
