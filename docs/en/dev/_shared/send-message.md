<!-- #region reply -->
<span id="reply-with-text-and-an-image"></span>

## Reply with text and an image {#reply}

Put `menu.png` next to `main.py` in the [minimal example](./simple.md). Replace `main.py` and reload the plugin. Send `/menu` to receive a single reply with text followed by the image. If the file is missing, you’ll get a text reply instead.
<!-- #endregion reply -->

<!-- #region proactive -->
<span id="immediate-replies-and-proactive-messages"></span>

## Immediate replies and proactive messages {#proactive}

Send `/notifytest` to test both delivery paths. The first message is sent immediately through the current event. The second uses only the chat address, as a scheduled reminder would. Some platforms restrict proactive messages.
<!-- #endregion proactive -->

<!-- #region media -->
<span id="rich-media-messages"></span>

## Rich media messages {#media}

A message can contain several segments. The following handler snippet mentions the sender, then adds text and an image. Replace the sample URLs and paths with accessible resources. File size and format limits vary by platform.
<!-- #endregion media -->

<!-- #region buttons -->
<span id="interactive-buttons"></span>

## Interactive buttons {#buttons}

Send `/buttons`. The confirmation button triggers a callback and the docs button opens a link. Group the `Button` components in one `ActionRow`.

| Support | Platforms |
| --- | --- |
| Callback and URL buttons | QQ Official Bot, Telegram, Lark, DingTalk, Discord, Slack, LINE, KOOK, Satori, WeCom (including WeChat Customer Service), WeCom AI Bot, WebChat |
| Callback buttons with regular links for URL actions | Mattermost |
| Text or link fallback without button callbacks | OneBot v11 (aiocqhttp), Misskey, Weixin Official Account, Weixin Personal (weixin_oc) |

Satori button support depends on the connected platform and client. Mattermost callback buttons require a callback URL reachable by the Mattermost server. For platforms using text fallbacks, set `fallback_text` to explain the available text commands.
<!-- #endregion buttons -->

<!-- #region behavior -->
- `action_timeout` sets the lifetime of the row's callback buttons in seconds. Supply a finite positive number or use the default `None` for unlimited time. The shared deadline starts when the row is first rendered for sending.
- The deadline is persisted with the callback data and survives restarts. Expired clicks receive “按钮已过期，请重新发起操作。 / This button has expired. Please start again.” without running plugin handlers. Telegram uses an alert. Discord and Slack use replies visible only to the clicking user. Other platforms send a message, with WeCom AI Bot updating its card. Repeated expired clicks also receive the notice. Operations already accepted can finish, and buttons may remain visible in the original message.

Callback data must be JSON-compatible. After a click, use `event.get_button_interaction()` to read `interaction.data` and the button ID in `interaction.action_id`. Prefix IDs with your plugin name. URL buttons open links without a callback or timeout.

To display a custom card that can update in WebChat, see [interactive message components](./plugin-views/chat-message.md).
<!-- #endregion behavior -->

<!-- #region video -->
<span id="sending-video-messages"></span>

## Send a video {#video}

Add this method to the plugin class and replace the example URL with a direct video link.
<!-- #endregion video -->

<!-- #region forward -->
![Video message](https://files.astrbot.app/docs/source/images/plugin/db93a2bb-671c-4332-b8ba-9a91c35623c2.png)

<span id="sending-group-forward-messages"></span>

## Send a merged forward {#forward}

OneBot v11 supports merged forwards. Each `Node` represents a sender and their message chain. This method builds a single node.
<!-- #endregion forward -->
