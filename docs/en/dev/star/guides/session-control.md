
# Session Control

> v3.4.36 and above

Why do we need session control? Consider a Chinese idiom chain game plugin where a user or group needs to have multiple conversations with the bot rather than a one-time command. This is when session control becomes necessary.

```txt
User: /idiom-chain
Bot: Please send an idiom
User: One horse takes the lead (一马当先)
Bot: Foresight (先见之明)
User: Keen observation (明察秋毫)
...
```

AstrBot provides out-of-the-box session control functionality:

Follow-up input is routed by the core pipeline, rather than the built-in plugin's former `handle_session_control_agent` handler. A matching active waiter allows input without another mention or wake prefix. After whitelist, session-status, rate-limit, content-safety checks, and preprocessing, `ProcessStage` dispatches the input before ordinary plugin handlers or the Agent. Consumed input does not continue to those handlers; `@session_waiter` usage is unchanged.

Import:

```py
import astrbot.api.message_components as Comp
# Before AstrBot v4.30.0:
# from astrbot.core.utils.session_waiter import session_waiter, SessionController
from astrbot.api.util import (
    session_waiter,
    SessionController,
)
```

Code within the handler can be written as follows:

```python
from astrbot.api.event import filter, AstrMessageEvent


@filter.command("idiom-chain")
async def handle_empty_mention(self, event: AstrMessageEvent):
    """Idiom chain game implementation"""
    try:
        yield event.plain_result("Please send an idiom~")

        # How to use the session controller
        @session_waiter(
            timeout=60, record_history_chains=False
        )  # Register a session controller with a 60-second timeout, without recording message history
        async def empty_mention_waiter(
            controller: SessionController, event: AstrMessageEvent
        ):
            idiom = (
                event.message_str
            )  # The idiom sent by the user, e.g., "one horse takes the lead"

            if (
                idiom == "exit"
            ):  # If the user wants to exit the idiom chain game by typing "exit"
                await event.send(event.plain_result("Exited the idiom chain game~"))
                controller.stop()  # Stop the session controller, which will end immediately.
                return

            if len(idiom) != 4:  # If the user's input is not a 4-character idiom
                await event.send(
                    event.plain_result("The idiom must be four characters~")
                )  # Send a reply, cannot use yield
                return
                # Exit the current method without executing subsequent logic, but the session is not interrupted; subsequent user input will still enter the current session

            # ...
            message_result = event.make_result()
            message_result.chain = [
                Comp.Plain("Foresight")
            ]  # import astrbot.api.message_components as Comp
            await event.send(message_result)  # Send a reply, cannot use yield

            controller.keep(
                timeout=60, reset_timeout=True
            )  # Reset timeout to 60s. If not reset, it will continue the previous timeout countdown.

            # controller.stop() # Stop the session controller, which will end immediately.
            # If history chains are recorded, you can retrieve them via controller.get_history_chains()

        try:
            await empty_mention_waiter(event)
        except (
            TimeoutError
        ) as _:  # When timeout occurs, the session controller will raise TimeoutError
            yield event.plain_result("You timed out!")
        except Exception as e:
            yield event.plain_result(
                "An error occurred, please contact the administrator: " + str(e)
            )
        finally:
            event.stop_event()
    except Exception as e:
        self.logger.error("handle_empty_mention error: %s", e)
```

Once the session controller is activated, messages subsequently sent by that sender will first be processed by the `empty_mention_waiter` function you defined above, until the session controller is stopped or times out.

> [!WARNING]
> **Decorator & Return Value Caveats**:
> - `@session_waiter` must decorate a **2-argument** async function `(controller, event)` (typically an inner closure inside your handler). **Do not decorate a bound class method** `(self, controller, event)`, as `self` will be passed as `event` and crash.
> - Extra `*args`/`**kwargs` passed to the waiter wrapper are ignored, and `await waiter_fn(event)` **always returns `None`**. Write collected state to an enclosing closure variable (`nonlocal` or a mutable container) to return data to the outer handler.

## SessionController

Used by developers to control whether a session should end, and to retrieve message history chains.

- `keep(timeout: float = 0, reset_timeout: bool = False)`: Keep this session alive.
  - `timeout` (`float`, default `0`): Duration in seconds. **Calling `controller.keep(reset_timeout=True)` without `timeout > 0` stops the session immediately.**
  - `reset_timeout` (`bool`): When `True`, resets the timer to `timeout` (must be `> 0`); when `False`, adds `timeout` to the remaining time (may be negative).
- `stop(error: Exception | None = None)`: End this session. If `error` is supplied, it is re-raised at the outer `await waiter_fn(event)` (uncaught exceptions inside the callback also stop the session and propagate).
- `get_history_chains() -> list[list[Comp.BaseMessageComponent]]`: Retrieve recorded message history chains.

## Custom Session ID Filter

By default (`DefaultSessionFilter`), the session controller keys sessions by **`event.unified_msg_origin`**. To customize grouping — for example, treating an entire group as one session even when conversation isolation is enabled, or isolating by `sender_id` — subclass `SessionFilter` and pass `session_filter`:

```py
import astrbot.api.message_components as Comp
# Before AstrBot v4.30.0:
# from astrbot.core.utils.session_waiter import session_waiter, SessionFilter, SessionController
from astrbot.api.util import (
    session_waiter,
    SessionFilter,
    SessionController,
)


# Using the handler from above
# ...
class GroupSessionFilter(SessionFilter):
    def filter(self, event: AstrMessageEvent) -> str:
        gid = event.get_group_id()
        if gid:
            # Always include platform_id to avoid cross-platform group ID collisions
            return f"{event.get_platform_id()}:group:{gid}"
        return event.unified_msg_origin


await empty_mention_waiter(
    event, session_filter=GroupSessionFilter()
)  # Pass in session_filter here
# ...
```

> [!WARNING]
> The waiter registry (`USER_SESSIONS`) is a **single global dictionary shared across all plugins and platforms**. Starting a second waiter with the same key silently overwrites the first (stranding it until timeout). Always include `event.get_platform_id()` in custom `SessionFilter` keys and never return `""`.

After this setup, when a user in a group sends a message, the session controller will treat the entire group as one session, and messages from other users in the group will also be considered part of the same session.

You can even use this feature to enable team-based activities within groups!
