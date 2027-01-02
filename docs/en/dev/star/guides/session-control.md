# Wait for a reply

<!--@include: ../../_shared/session-control.md#intro-->

```python
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Star
from astrbot.api.util import SessionController, SessionFilter, session_waiter


class SenderFilter(SessionFilter):
    def filter(self, event: AstrMessageEvent) -> str:
        return f"{event.unified_msg_origin}:{event.get_sender_id()}"


class HelloPlugin(Star):
    @filter.command("choose")
    async def choose(self, event: AstrMessageEvent):
        @session_waiter(timeout=30)
        async def accept(controller: SessionController, reply: AstrMessageEvent):
            choice = reply.get_message_str().strip().casefold()
            if choice in {"tea", "coffee"}:
                text = f"You chose {choice}."
            else:
                text = "Please try /choose again."
            await reply.send(reply.plain_result(text))
            controller.stop()

        yield event.plain_result("Tea or coffee?")
        try:
            await accept(event, session_filter=SenderFilter())
        except TimeoutError:
            yield event.plain_result("Time is up.")
        finally:
            event.stop_event()
```

`@session_waiter` is available since v3.4.36. Before v4.30.0 import waiter types from `astrbot.core.utils.session_waiter`. The callback receives the new event as `reply`. Use `await reply.send(...)` to respond from the callback.

<span id="custom-session-id-filter"></span>

<!--@include: ../../_shared/session-control.md#match-->

`SessionFilter.filter()` must return the same key for the initial and follow-up messages. Replace `SenderFilter` with this `GroupFilter` to let the entire group participate even when conversation isolation is enabled.

```python
class GroupFilter(SessionFilter):
    def filter(self, event: AstrMessageEvent) -> str:
        group_id = event.get_group_id()
        if group_id:
            return f"{event.get_platform_id()}:group:{group_id}"
        return event.unified_msg_origin
```

<span id="receive-the-next-message-without-prompting"></span>

## Receive the next message without prompting {#next}

If you have already sent a prompt, omit the first `yield`. The waiter registers when you call `await accept(event, session_filter=SenderFilter())`. Calling `controller.stop()` in the callback lets the command handler resume.

<span id="sessioncontroller"></span>

<!--@include: ../../_shared/session-control.md#turns-->

Use `SessionController` inside the callback. Returning from the callback without stopping the controller leaves the previous countdown running.

- `controller.keep(timeout=60, reset_timeout=True)` starts a fresh countdown. A nonpositive timeout ends the wait immediately.
- `controller.keep(timeout=10)` adds ten seconds to the remaining time. Use a negative number to shorten it.
- `controller.stop()` ends the wait. A timeout raises `TimeoutError` at the call to the waiter.
- With `@session_waiter(record_history_chains=True)`, `controller.get_history_chains()` returns the message chains received so far.
