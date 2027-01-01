# Wait for a reply

<!--@include: ../../_shared/session-control.md#intro-->

In [`metadata.yaml`](./plugin-metadata.md#capabilities), request `message.wait` for the waiter and `message.send` for the prompt sent by `session.ask()`.

```yaml
capabilities:
  required:
    - id: message.wait
    - id: message.send
```

```python
from astrbot_plugin import MessageEvent, SenderSessionFilter, Star, on


class HelloPlugin(Star):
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

<!--@include: ../../_shared/session-control.md#match-->

For most exchanges, use a built-in filter. Import both from `astrbot_plugin`.

| Argument to `wait` | Matching messages |
| --- | --- |
| Omit `filter` or pass `filter=DefaultSessionFilter()` | Same platform instance, message type and session ID |
| `filter=SenderSessionFilter()` | Same chat and same sender ID |

To also require the sender’s role to stay the same, define a custom filter. Put this class before `HelloPlugin` and change `filter=SenderSessionFilter()` to `filter=SameRoleFilter()`.

```python
from astrbot_plugin import MessageEvent, SenderSessionFilter, SessionFilter


class SameRoleFilter(SessionFilter):
    umo_scoped = True

    def filter(self, event: MessageEvent) -> str:
        key = SenderSessionFilter().filter(event)
        return f"{key}:{event.message.role.value}"
```

Custom filters run in the Runner. The key returned for the incoming reply must equal the key for the initiating event. Set `umo_scoped = True` only if the filter can never match across chats, so the host can skip unrelated chats.

<span id="receive-the-next-message-without-prompting"></span>

## Receive the next message without prompting {#next}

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

<!--@include: ../../_shared/session-control.md#turns-->

- The default timeout is 60 seconds per turn. Set a positive number of seconds on `wait` or override it for a single `next` or `ask` call. For more turns, repeat the call inside the same block.
- A message stops propagating after successful delivery to the waiter. Avoid overlapping waits on the same session key. Registering again from the same plugin replaces its previous wait. If another plugin holds that key, registration raises `Conflict`.

Call the waiter repeatedly inside the same `async with` block for multiple turns. This command-handler snippet restarts the timeout after each answer. It needs `message.wait` and `message.send`.

```python
async with self.context.sessions.wait(
    event, filter=SenderSessionFilter(), timeout=60
) as session:
    try:
        first = await session.ask("Tea or coffee?")
        choice = first.get_message_str().strip().casefold()
        if choice not in {"tea", "coffee"}:
            return event.plain_result("Order cancelled.")
        answer = await session.ask(f"Confirm {choice}? Reply yes.", timeout=15)
    except TimeoutError:
        return event.plain_result("Order expired.")

if answer.get_message_str().strip().casefold() != "yes":
    return event.plain_result("Order cancelled.")
return event.plain_result(f"Ordered {choice}.")
```
