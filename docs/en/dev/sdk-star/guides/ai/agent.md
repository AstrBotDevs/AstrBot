# Agents

<!--@include: ../../../_shared/ai/agent.md#intro-->

Try each example separately as `main.py` in the [glossary plugin](../ai.md). Both require the same capability in `metadata.yaml`.

```yaml
capabilities:
  required:
    - id: agent.run
```

<!--@include: ../../../_shared/ai/agent.md#recap-->

```python
from astrbot_plugin import MessageEvent, Star, on
from astrbot_plugin.agents import PlainInput


class GlossaryPlugin(Star):
    @on.command("recap")
    async def recap(self, event: MessageEvent) -> None:
        run = await self.context.agent.run_turn(
            source_event=event,
            input_message=[PlainInput("Summarize our conversation in three sentences.")],
            send_to_user=True,
        )
        await run.result()
```

<!--@include: ../../../_shared/ai/agent.md#delivery-->

For prepared messages, set `send_to_user=False` and read `output.ready` from the [runtime events](#runtime-events). Import `chain_from_content` from `astrbot_plugin.agents` and call `chain_from_content(item.payload.content)`. Use `item.payload.target_umo` to choose the [destination](../send-message.md). Proactive delivery requires `message.send`.

Pass JSON-compatible `metadata` to `run_turn()` so [event hooks](../hooks.md) can identify a turn with `event.get_extra("agent_metadata")`. `follow_up()` does not inherit it. To supply another marker, call `run_turn()` again with `conversation_id`.

<!--@include: ../../../_shared/ai/agent.md#continue-turn-->

<!--@include: ../../../_shared/ai/agent.md#runtime-events-->

<!--@include: ../../../_shared/ai/agent.md#custom-agent-->

Private tools do not require `llm.tool.register`.

```python
from astrbot_plugin import Star, on
from astrbot_plugin.agents import PlainInput, TurnStatus


async def lookup_price(drink: str) -> str:
    """Return the unit price of a drink in USD."""
    return {"tea": "$3", "coffee": "$4"}.get(drink.casefold(), "Unknown drink")


class GlossaryPlugin(Star):
    @on.command("quote")
    async def quote(self) -> str:
        agent = await self.context.agent.create(
            system_prompt="Call lookup_price with tea or coffee to get unit prices.",
            tools=[lookup_price],
        )
        async with agent:
            run = await agent.run_turn(
                input_message=[PlainInput("How much are two cups of tea?")],
            )
            result = await run.result()
        if result.status == TurnStatus.COMPLETED and result.text:
            return result.text
        return "Could not get a quote."
```

An independent agent starts with an empty history and its own tools and instructions. It has no delivery target, so the command returns the final text. Leaving `async with` closes the agent and releases its private tools. For follow-up questions, call `agent.run_turn()` again inside the same block.

### Ask a follow-up question {#independent-follow-up}

To ask about the previous quote, add this block inside `async with agent:` immediately after the first `result = await run.result()`. It reuses the same tools and context.

```python
if result.status == TurnStatus.COMPLETED:
    follow = await run.follow_up(
        input_message=[PlainInput("What if I add a coffee?")]
    )
    result = await follow.result()
if result.error is not None:
    self.logger.warning("Quote failed: %s", result.error.code)
```

`agent.create()` uses the host’s selected model and allows up to 30 steps per turn by default. Set `provider_id` to choose a model or `max_steps` to change the limit. With `persistent=True` the host saves the history and exposes the ID as `agent.conversation_id`. By default the history is temporary. You cannot reuse the handle after closing it.

To offer a tool in regular chats too, [register it](./tools.md) and pass its registered name in `tools`.
