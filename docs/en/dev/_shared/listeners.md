<!-- #region intro -->
A listener handles messages that people send naturally. For example, you can reply `Pong!` to a private message containing just `ping` without asking anyone to remember a command prefix.

## Listen for ordinary messages {#messages}

Keep using `HelloPlugin` from the [minimal example](./simple.md). To keep your `/hello` command as well, add the `ping` method to your existing class and include the imports at the top of the file.
<!-- #endregion intro -->

<!-- #region filters -->
Reload the plugin and send `ping` in a private chat. You should receive `Pong!`. Try `ping123` or send `ping` in a group chat. Neither should trigger this listener.

## Filter messages {#filters}

The example checks two conditions. The message must be private and the text must equal `ping` after trimming whitespace. Regular expressions search within the text. The `^` and `$` anchors match the start and end.
<!-- #endregion filters -->

<!-- #region combine -->
## Combine filters {#combine}

Suppose you only want to respond to `ping` in Telegram or Discord group chats. Add this method to your plugin class to combine a message type, platforms and a regular expression.

All conditions must match. When a condition accepts multiple values, any one of them can match. For the distinction between adapter types and platform instance IDs, see [Platform and plugin information](./other.md#platform).
<!-- #endregion combine -->

<!-- #region interaction -->
## Handle buttons and view actions {#interactions}

When someone clicks a button, the platform can send an action ID. Choose the handler that matches the interaction.

- [Message buttons](./send-message.md#buttons) send a button action and its data.
- [Interactive message components](./plugin-views/chat-message.md) send actions declared by the view.
- To handle just the next reply to a particular command, [wait for a reply](./session-control.md) inside that command.

Several listeners and commands can match one message. To change the order or stop processing after a reply, see [priority and propagation](./listen-message-event.md#priority).
<!-- #endregion interaction -->
