<!-- #region overview -->
## What is an AstrBot plugin? {#what-is-a-plugin}

A plugin extends what AstrBot can do. With a little Python, you can teach a bot to respond to commands in a chat app, query an external service, or give an AI model a tool it can call.

For example, a to-do plugin could support this conversation.

> **User**　`/todo add Mail the package tomorrow`
>
> **Bot**　Added “Mail the package tomorrow.”
>
> **User**　`/todo list`
>
> **Bot**　You have one task. Mail the package tomorrow.

AstrBot receives the message, matches the command, and sends the reply to the original conversation. Your plugin reads the task, saves it, and prepares the reply.

## What can a plugin do? {#features}

With plugins, you can bring any idea to life on your chat platform, from custom commands to AI-powered features and more.

- **Handle messages.** Register a [command](./guides/commands.md) for `/todo` or use a [listener](./guides/listeners.md) to respond to ordinary messages.
- **Save data.** Use [plugin storage](./guides/storage.md) to keep a separate list for each user. Tasks survive a plugin reload.
- **Give AI access to your code.** Register the lookup function as a [tool](./guides/ai/tools.md). When someone asks “What do I need to do tomorrow?”, the model can call it to retrieve their tasks.
- **Send messages.** [Render the list as an image](./guides/html-to-pic.md) or [send a reminder](./guides/send-message.md#proactive) at a scheduled time.
- **[Call another plugin’s service](./guides/plugin-services.md).** A to-do plugin can offer a lookup service. A daily briefing plugin can call it to include tasks due today in its report.
- **[Build a plugin view](./guides/plugin-views/index.md).** Create a task board in the AstrBot WebUI where users can filter tasks by due date and check off completed items.

## How do In-Process and SDK plugins differ? {#api-preference}

Both APIs can implement the to-do plugin. They differ in where your code runs and how it interacts with AstrBot Core.

- **In-Process** plugins share a Python process with Core and can access the event object directly. Choose this API when maintaining a plugin that uses `astrbot.api`.
- **SDK** plugins run in a separate process called a Runner. They receive event snapshots and call authorized services through `astrbot_plugin`. **We recommend the SDK for new plugins on AstrBot 4.31 and later.**

Consider a simpler command. When Moon sends `/hello`, the bot replies `Hello, Moon!`. Switch **API Preference** to compare the two implementations of the same command.
<!-- #endregion overview -->

<!-- #region runtime -->
### Why AstrBot introduced a new runtime {#why-sdk}

Someone asks the bot for a weather forecast in a chat app. If an in-process plugin makes a blocking HTTP request inside its async handler, it stalls Core's event loop. Another user sending `/hello` may have to wait for the forecast too. The plugin also shares Core's Python environment, so upgrading its dependencies can affect other plugins.

The runtime introduced in AstrBot 4.31 moves plugin code and dependencies out of Core's process. Core monitors local Runners and can restart a Runner after a crash.

### SDK plugin runtime model {#runtime-architecture}

The **message pipeline** is the sequence of stages AstrBot Core runs to match commands, parse arguments, invoke handlers, and deliver replies. Both plugin types use this pipeline. Core calls In-Process plugin methods directly. SDK plugin methods run in a separate process.

#### Runtime components {#runtime-components}

- **Host** refers to AstrBot Core. It uses the SDK Bridge to register handlers in the message pipeline and expose services such as messaging, model calls, and storage.
- **Runner** loads SDK plugins in a process separate from Core. It creates the plugin instance from `runtime.entrypoint` in `metadata.yaml` and executes the requested methods.
- **Plugin SDK** provides the types, decorators, and service interfaces for writing plugins. Python plugins import `Star`, `MessageEvent`, and `on` from `astrbot_plugin` and access Host services through `self.context`.

The Host and Runner communicate over **bidirectional remote procedure calls (RPC)**. The Host can invoke plugin handlers, and the plugin can request operations from the Host through the SDK. Local Runners started by Core use standard input and output (stdio). Runners started independently with Astr CLI use WebSocket.

#### Handler registration and invocation {#handler-invocation}

A **handler** is a plugin method that responds to a particular event. In the SDK version of `/hello`, `@on.command("hello")` declares the matching rule and `greet` is the handler.

**Registration** takes place when the plugin loads. The Host and Runner negotiate a protocol version during the **handshake**. The Runner reports the handler ID, command name, and parameter definitions to the Host. Core registers the command using this information. The implementation of `greet` stays in the Runner.

**Invocation** takes place when a command matches. The Host sends the handler ID and an **event snapshot** to the Runner. The snapshot contains the message, sender, conversation, and command arguments for that invocation. The Runner reconstructs an SDK `MessageEvent` from the snapshot and passes it to `greet`. The original `AstrMessageEvent` object stays in Core.

```mermaid
sequenceDiagram
    accDescr: After registration, Moon sends /hello. Core matches the command and sends the handler ID and event snapshot to the Runner. The Runner executes greet and yields the result. Core sends the greeting back to the original conversation.
    participant U as Chat app
    participant H as Core (Host)
    participant R as Runner
    U->>H: Moon sends /hello
    H->>H: Match /hello
    H->>R: Handler ID + snapshot
    R->>R: Run greet(event)
    R-->>H: Yield reply
    H-->>U: Hello, Moon!
    H-->>R: Acknowledge yield
```

At `yield event.plain_result(...)`, `greet` pauses and the Runner hands the result to Core. Core sends the reply back to the original conversation through the platform adapter. Once the remaining pipeline stages finish, Core sends an acknowledgement (`ack`) to the Runner, which resumes `greet` after `yield`.

#### Capabilities and grants {#capability-grants}

A **capability** identifies a set of operations the Host controls, such as `message.send`. A plugin declares the capabilities it needs under [`capabilities`](../sdk-star/guides/plugin-metadata.md#capabilities) in `metadata.yaml`. A **grant** records the capability the Host allows the plugin to use and the scope of that access. The Host checks each service request against the plugin's grants.

- **Replying to a command.** The `greet` handler uses `yield` to submit a result for the current invocation. This requires no additional `message.send` grant.
- **[Sending a reminder proactively](../sdk-star/guides/send-message.md#proactive).** The plugin calls `self.context.messages.send(...)` to ask the Host to send a message to a specific conversation. This requires a `message.send` grant.

> [!NOTE]
> Grants govern access to Host services. The deployment environment controls the plugin process's access to local files and the network. Only install plugins you trust.
<!-- #endregion runtime -->
