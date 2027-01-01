<!-- #region intro -->
Use hooks to adjust a prompt, count tool calls or add a signature to a reply. To run code when the user sends a particular message, see [commands](./commands.md) or [message listeners](./listeners.md).

## Choose when to run {#hooks}

The built-in main agent may make several model requests and tool calls in a turn. Delegated subagents skip the main agent hooks below.

| Task | Stage |
| --- | --- |
| Allocate resources, handle settings changes and clean up | [Plugin lifecycle](#lifecycle) |
| Edit prompts, observe streamed text or process a response | [Model requests](#model) |
| Count tool calls or find out why an agent stopped | [Agent and tools](#agent) |
| Decorate a reply or record delivery | [Message delivery](#delivery) |
| Observe plugin loads, unloads or message handler failures | [Plugin events](#plugins) |

Add the async methods you need to the plugin class in the [minimal example](./simple.md). Put the imports at the top of the file. Register one hook per method and return `None` without using `yield`. See [priority](./listen-message-event.md#priority) for ordering within a stage.
<!-- #endregion intro -->

<!-- #region lifecycle -->
## Plugin lifecycle {#lifecycle}

Try the following as a complete `main.py`. Reload the plugin and look for the startup and cleanup messages in the logs. To observe other plugins, see [plugin events](#plugins).
<!-- #endregion lifecycle -->

<!-- #region model -->
## Model requests {#model}

### On Waiting for LLM Request

This runs after AstrBot decides to call a model but before it acquires the session lock. Use it to record when the wait begins.
<!-- #endregion model -->

<!-- #region sections -->
Sections follow hook execution order. Reusing a name updates the section in place. Each plugin owns its own names.

Core saves a snapshot of named instructions on first use. Each request collects fresh declarations from active plugins and withdraws any sections they omit. A persona change or withdrawal rebuilds the full system prompt. Keep secrets and temporary private data out of named sections.

When a plugin updates a section, the native agent can keep the original prompt prefix and put the change in a `<system-reminder>` at the start of that turn’s user message. The reminder has user-role priority. Only the model request includes the reminder. The stored user message stays unchanged. After context compaction, Core rebuilds the full prompt from the current sections.
<!-- #endregion sections -->

<!-- #region batching -->
The first increment of each part is delivered immediately. Subsequent increments are combined until the count limit or the time window is reached. Switching between text and reasoning, changing parts or ending the stream flushes the pending batch. Single increments longer than 1,024 characters are delivered directly.

| `batching` | Max text increments | Max reasoning increments | Window |
| --- | ---: | ---: | ---: |
| `light` | 3 | 5 | 25 ms |
| `moderate` (default) | 9 | 15 | 60 ms |
| `heavy` | 30 | 50 | 200 ms |

Use `light` for responsive UI updates or `heavy` for periodic statistics. Each hook can choose independently. Omitting the option selects `moderate`.

Non-streaming requests and direct model calls from plugins skip this hook. The stream never replays the complete response. Each observer processes batches in order. The agent waits when a queue fills and when the request ends. For the complete reply, use the next hook.
<!-- #endregion batching -->

<!-- #region agent -->
## Agent and tools {#agent}

One agent run can include several tool calls. Before each call you can inspect its name and arguments. The result arrives after execution. Use the agent start and end hooks to time the entire run.
<!-- #endregion agent -->

<!-- #region delivery -->
## Message delivery {#delivery}

To add a prefix, suffix or image, edit the [message chain](./send-message.md) before AstrBot hands it to the platform. Use the post-send hook for statistics. It cannot change the message already sent.
<!-- #endregion delivery -->

<!-- #region plugins -->
## Plugin events {#plugins}

Load and unload notifications identify the affected plugin. The error hook runs when a plugin fails while handling a message. Log the plugin and method names to avoid exposing message content or credentials.
<!-- #endregion plugins -->
