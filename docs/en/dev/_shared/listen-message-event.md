<!-- #region event -->
In the [minimal example](./simple.md), you registered a command for `/hello`. What if you also want to respond when someone just types `hello`?

Both cases start with a message event. With **commands**, AstrBot matches the command name and parses arguments for you. **Listeners** let you filter messages by content, origin or other conditions. **Event hooks** run at specific stages, such as when AstrBot requests a model response or sends a reply.

| What you want to do | Choose | When it runs |
| --- | --- | --- |
| Parse two numbers from `/add 3 4` | [Commands](./commands.md) | After wake-up, when the command name and arguments match |
| Reply to `ping` in private chats or filter group messages by platform | [Listeners](./listeners.md) | When a message matches the filters, even without a command prefix |
| Add context before a model request or record the result after delivery | [Event hooks](./hooks.md) | When AstrBot reaches the registered stage |

Multi-level commands such as `/math add` and `/math sub` are covered under [command groups](./commands.md#groups). Some hooks run independently of a message, for example when a plugin loads, so a message object may be absent.

<span id="messages-and-events"></span>

## Messages and events {#event}

AstrBot wraps the platform message in an event and dispatches it to matching plugins. The unified message origin (UMO) identifies the platform instance, chat type and session ID. Use it for [proactive messages](./send-message.md#proactive) and [follow-up replies](./session-control.md).
<!-- #endregion event -->

<!-- #region chain -->
### Message chain

![message-chain](https://files.astrbot.app/docs/en/dev/star/guides/message-chain.svg)

A message chain preserves the order of its segments. One message might mention a user, add a caption and attach an image. Reading only the text loses the mention and attachment.

| Segment | Content |
| --- | --- |
| `Plain`, `At` | Text or a mention |
| `Image`, `Record`, `Video`, `File` | Image, voice message, video or file |
| `Face`, `Node`, `Nodes` | A face, a forward node or a collection of nodes on supported platforms such as OneBot v11 |
<!-- #endregion chain -->

<!-- #region priority -->
## Priority {#priority}

When several handlers match, higher `priority` values run first. The default is `0`. Ties follow registration order. Replace the `hello` method in your plugin class with the following one to run it before handlers with the default priority.
<!-- #endregion priority -->

<!-- #region stop -->
<span id="controlling-event-propagation"></span>

## Controlling event propagation {#propagation}

A command and a listener can match the same message. A reply lets the event continue by default. If the model also replies after your plugin has finished, stop propagation to skip subsequent handlers and model processing.
<!-- #endregion stop -->
