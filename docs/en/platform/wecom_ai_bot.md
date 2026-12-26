# Connect to WeCom AI Bot Platform

WeCom AI Bot is an official AI-friendly bot platform by WeCom. It can be used directly in one-on-one chats and internal group chats, and supports streaming responses.

AstrBot supports this platform since v4.3.5.

## Supported Basic Message Types

| Message Type | Receive | Send | Notes |
| --- | --- | --- | --- |
| Text | Yes | Yes | |
| Image | Yes | Yes | Requires message push Webhook URL to be configured. |
| Voice | No | Yes | Requires message push Webhook URL to be configured. |
| Video | No | Yes | Requires message push Webhook URL to be configured. |
| File | No | Yes | Requires message push Webhook URL to be configured. |

Proactive message push: Supported. Proactive messages outside agent wakeups use the message push Webhook; when an agent wakeup (including future tasks and their follow-up background or subagent turns) selects an existing WeCom conversation, the message is sent to that conversation through the long connection.

## Configure WeCom AI Bot

1. Sign in to [WeCom Admin Console](https://work.weixin.qq.com/wework_admin).
2. In the left sidebar, open `Management Tools` -> `AI Bot`, then click Create Bot.

![Management Tools - AI Bot](https://files.astrbot.app/docs/source/images/wecom_ai_bot/image-1.png)

3. Choose a connection mode at the bottom of the create page:

   - **Long Connection mode (recommended default)**: obtain the bot's `BotID` and `Secret`; no public IP or callback domain is required.
   - **API / Webhook mode**: choose `Create via API Mode`, fill bot name/avatar and other basic info, and generate `Token` and `EncodingAESKey` using random generation, without clicking Create yet.

![Create AI Bot Account](https://files.astrbot.app/docs/source/images/wecom_ai_bot/image.png)

## Configure AstrBot

1. Open AstrBot Dashboard, click `Platforms`, then click `+ Add Adapter`, choose `WeCom AI Bot`.

2. Fill in the fields matching the mode selected in WeCom (`ID` can be any unique value, and you can optionally set a friend welcome message):

   - **Long Connection mode (default)**: enter `BotID` and `Secret`, then click `Save`. No callback URL setup is needed.
   - **Webhook mode**: switch the connection mode to Webhook, enter the bot name, `Token`, and `EncodingAESKey` (`port` defaults to `6198`). Keep `Unified Webhook Mode` enabled and click `Save`.

3. (Webhook mode only) Return to the WeCom AI Bot create page and set `URL`:

   - If unified mode is enabled, AstrBot generates a unique callback URL after save. Copy it from `Data & Logs → Logs`, or select the bot in `Platforms` and click `View Webhook URL`.
   - If unified mode is disabled, use `http://IP:port/webhook/wecom-ai-bot`.

> It is recommended to use a domain + reverse proxy + HTTPS forwarding requests to AstrBot port `6185` (when Unified Webhook Mode is enabled) or your configured adapter port (when disabled). You can also use [Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/connections/connect-apps/install-and-setup/tunnel-guide/).

4. (Webhook mode only) Click `Create`. If successful, you will enter the bot details page.
If you see `Service did not respond correctly`, re-check AstrBot config and firewall rules.

![Bot Details](https://files.astrbot.app/docs/source/images/wecom_ai_bot/image-3.png)

5. Optional (recommended): Configure WeCom message push Webhook URL.
By default, WeCom AI Bot replies only when users send messages first. To enable proactive notifications, open an internal WeCom group, go to group settings → message push, create a push bot, and paste its Webhook URL here (requires AstrBot `>= v4.15.0`). WeCom AI Bot only supports text and image replies natively; once configured, AstrBot uses the push Webhook to deliver video, audio, and file messages as well. **Configuring this option is strongly recommended for full message-type support.**

6. Optional (recommended): Enable `Send messages via Webhook only` for richer multi-message output (such as consecutive replies or messages with images/files) and to bypass single-bubble reply limits. **If you do not need the native typewriter streaming effect, enabling this option is strongly recommended.** This option requires the message push Webhook URL from step 5.

When a future task or a follow-up background or subagent wakeup selects a WeCom conversation under `Deliver to`, the message is sent to that private chat or group through the long connection. Enable long connection mode and disable `Send messages via Webhook only`; if the long connection is unavailable, the message is not sent to the group Webhook instead. Images, voice, video, and files are not supported for this delivery path. Future tasks without a delivery target do not automatically deliver results, and proactive messages outside agent wakeups still use the configured Webhook.

## Use the Bot

### Add Bot to Group Chat

In WeCom client internal group chat, click Add Member -> AI Bot, select the bot you created, and add it.

![Add Member](https://files.astrbot.app/docs/source/images/wecom_ai_bot/image-4.png)

![Added Successfully](https://files.astrbot.app/docs/source/images/wecom_ai_bot/image-5.png)

### Chat with the Bot

Send a message in private chat or group chat to talk to the bot.

If you need typing-like streaming effect, enable `Streaming Reply` in AstrBot.

![Streaming Reply](https://files.astrbot.app/docs/source/images/wecom_ai_bot/image-6.png)

## Help & Support

If you have issues during setup/use or need enterprise support, contact: [community@astrbot.app](mailto:community@astrbot.app).
