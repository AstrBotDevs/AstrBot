<!-- #region intro -->
Use a session agent to continue a conversation. The built-in agent uses the session’s persona, history, tools, skills, and hooks. For a task with its own instructions and tools, [build a custom agent](#build-agent).
<!-- #endregion intro -->

<!-- #region recap -->
## Run the session agent {#run-session-agent}

Reload the plugin and send `/recap` to summarize the current conversation in three sentences. Pass the current event as `source_event` to identify the triggering message and session.
<!-- #endregion recap -->

<!-- #region delivery -->
`run_turn()` submits a turn and returns a handle. Turns in the same session run in order. `await run.result()` waits for execution, history persistence, and output handling.

- With `send_to_user=True`, AstrBot handles delivery and skips the default model reply once it accepts the turn. Other plugins can still process the message. Avoid sending `result.text` a second time.
- With the default `send_to_user=False`, the plugin handles the result and the original message keeps its normal reply behavior. Both modes save the turn to history.

The agent uses the current conversation by default. Pass `conversation_id=cid` to use another existing conversation in this session. Call `await run.cancel()` to stop the turn. Cancelling the task waiting for a result leaves the turn running.
<!-- #endregion delivery -->

<!-- #region continue-turn -->
### Continue or steer a turn {#follow-up}

```py
# Queue another turn in this exact conversation, inheriting the output policy.
next_run = await run.follow_up(
    input_message=[PlainInput(text="Now suggest three improvements.")],
)

# Submit steering while the current turn is still active.
receipt = await run.steer(
    input_message=[PlainInput(text="Also focus on safety concerns.")],
)
if receipt is not None:
    consumed = await receipt
```

`follow_up()` queues a turn in the original runtime and conversation. `steer()` adds input to an active turn: it returns `None` if rejected, or an `InputReceipt` whose awaited boolean indicates whether the input was consumed and saved. Rejected input is not queued automatically. Steering images and files are currently passed as text references.

In the native runtime, steering interrupts in-progress model generation and starts a new model request in the same turn with the additional input. If a tool batch is already executing, the runner waits for its results and adds the steering input before the next model request. A temporary reminder asks the model to briefly explain how it will adjust when the steer changes its approach and work remains.

For event-backed main sessions, user and assistant messages are committed incrementally. Assistant tool calls are committed before tool execution, and tool results are stored as `message.appended`. `tool.started` and `tool.finished` remain runtime notifications and are not stored in the conversation journal. Missing tool results after an interrupted execution are represented as unknown results when preparing the next turn.

Call `session = await run.get_session()` to read the latest session snapshot. Its `state` is `idle`, `queued`, `running`, or `closed`. It also contains `ref`, `pending_turn_count`, and `active_turn_id`.

Core resolves permissions from `source_event` or the current active same-UMO event. Background calls without a source run as members. A source event from another UMO is rejected.

A tool must not wait for another queued turn in its own session: that turn is waiting for the tool's current turn to finish. Submit and return, or use steering as appropriate.
<!-- #endregion continue-turn -->

<!-- #region runtime-events -->
## Read runtime events {#runtime-events}

In the `/recap` handler above, replace `await run.result()` with the following block, keeping the indentation. `run.events()` yields typed events with a `type` name and `payload` data. Readers can replay events independently. Reading events does not send messages.

```python
async for item in run.events():
    if item.type == "text.delta":
        print(item.payload.text, end="")
    elif item.type == "message.completed":
        print(item.payload.message_id, item.payload.content)

result = await run.result()
print(result.status, result.text)
```

| Event | Use |
| --- | --- |
| `text.delta`, `reasoning.delta` | Display incremental content. |
| `message.completed` | Replace a message's deltas with its complete snapshot, matched by `message_id`. |
| `output.ready` | Collect prepared messages when `send_to_user=False`. |
| `tool.started/progress/finished/rejected` | Track tool execution. |
| `request.started/finished` | Track provider calls. |
| `usage.updated` | Read cumulative usage; replace the previous snapshot rather than adding it. |
| `turn.started/prepared/finished` | Track turn lifecycle. `turn.finished` follows output handling. |

`result.content` contains the final reply; `result.text` extracts its plain text. `result.usage` contains cumulative usage and `result.metrics.steps` the executed step count. Unknown usage counts are `None`, not zero; cached input tokens are included in input tokens.
<!-- #endregion runtime-events -->

<!-- #region custom-agent -->
## Build a custom agent {#build-agent}

Select a chat model that supports tools, replace `main.py` with the example below, reload the plugin, and send `/quote`. The agent can call `lookup_price` to look up the price of tea ($3) and calculate the total for two cups ($6). Only this agent has access to the tool.
<!-- #endregion custom-agent -->
