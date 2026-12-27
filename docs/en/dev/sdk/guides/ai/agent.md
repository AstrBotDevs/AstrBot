# Agents

Use a session agent to continue the user's conversation. Create an independent agent to handle a separate task with a specific set of tools.

Try each example separately as `main.py` in the [glossary plugin](../ai.md). Both require the same capability in `metadata.yaml`.

```yaml
capabilities:
  required:
    - id: agent.run
```

## Run the session agent {#run-session-agent}

Send `/recap` to summarize the active conversation. Passing the current event as `source_event` identifies both the session and the message that triggered the command.

```python
from astrbot_plugin import MessageEvent, Star, on
from astrbot_plugin.agents import PlainInput


class Main(Star):
    @on.command("recap")
    async def recap(self, event: MessageEvent) -> None:
        run = await self.context.agent.run_turn(
            source_event=event,
            input_message=[PlainInput("Summarize our conversation in three sentences.")],
            send_to_user=True,
        )
        await run.result()
```

**Choose one sender for the reply.** This example sets `send_to_user=True`. Once AstrBot accepts the turn, it handles delivery and skips the default model reply for the triggering message. The handler waits for completion without returning `result.text` a second time.

The default is `send_to_user=False`. Your plugin can read `result = await run.result()` and decide how to use the output. The turn still enters the conversation history, and the original message retains its usual automatic reply behavior.

## Create an independent agent with a private tool {#build-agent}

Choose a chat model that supports tool calls, reload the plugin below, and send `/quote`. The agent can call `lookup_price` to find a unit price and calculate the total for two cups of tea. This private tool needs no `llm.tool.register` capability.

```python
from astrbot_plugin import Star, on
from astrbot_plugin.agents import PlainInput, TurnStatus


async def lookup_price(drink: str) -> str:
    """Return the unit price of a drink in USD."""
    return {"tea": "$3", "coffee": "$4"}.get(drink.casefold(), "Unknown drink")


class Main(Star):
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

## Read runtime events {#runtime-events}

`run_turn()` returns an `AgentRun`. Await `run.result()` for the final response or use `async for item in run.events():` to follow the turn as it runs. Call `await run.cancel()` to cancel the turn.

See the [agent service](https://astrbotdevs.github.io/astrbot-plugin-sdk/ref/agents/), [agent runs](https://astrbotdevs.github.io/astrbot-plugin-sdk/ref/run/), and [registering tools](./tools.md).
