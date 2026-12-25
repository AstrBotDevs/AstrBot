
# Connecting to Telegram

## Supported Message Types

> Version v4.15.0.

| Message Type | Receive Support | Send Support | Notes |
| --- | --- | --- | --- |
| Text | Yes | Yes | |
| Image | Yes | Yes | Stickers are handled as images; animated/video stickers use their static thumbnail plus emoji text when available |
| Voice | Yes | Yes | Received voice messages and audio files are converted to WAV |
| Video | Yes | Yes | Also supports receiving circular video notes |
| File | Yes | Yes | |

Media group (album) items arriving within the adapter's debounce window are aggregated before processing, and senders without a Telegram username fall back to their display name.

Proactive message push: Supported.

## 1. Create a Telegram Bot

First, open Telegram and search for `BotFather`. Click `Start`, then send `/newbot` and follow the prompts to enter your bot's name and username.

After successful creation, `BotFather` will provide you with a `token`. Please keep it secure.

If you need to use the bot in group chats, you must disable the bot's [Privacy mode](https://core.telegram.org/bots/features#privacy-mode). Send the `/setprivacy` command to `BotFather`, select your bot, and then choose `Disable`.

## 2. Configure AstrBot

1. Enter the AstrBot admin panel
2. Click `Platforms` in the left sidebar
3. Click `Add Adapter` above the bot list
4. Select `telegram`

Fill in the configuration fields that appear:

- ID: Enter any value to distinguish between different messaging platform instances.
- Enable: Check this option.
- Bot Token: Your Telegram bot's `token`.

Optional settings you can adjust as needed:

- Start Message (`start_message`): Reply sent when a user runs `/start`. Defaults to `Hello, I'm AstrBot!`.
- API URL (`telegram_api_base_url`) and File API URL (`telegram_file_base_url`): Default to `https://api.telegram.org/bot` and `https://api.telegram.org/file/bot`. Change these when using a self-hosted Bot API server or reverse proxy.
- Command Registration (`telegram_command_register`, enabled by default), Command Auto Refresh (`telegram_command_auto_refresh`, enabled by default; only takes effect when command registration is enabled), and Command Auto Refresh Interval (`telegram_command_register_interval`, default `300` seconds): Control automatic synchronization and periodic refresh of the Telegram bot command menu.
- Polling Restart Delay (`telegram_polling_restart_delay`, default `5.0` seconds, clamped to a minimum of `0.1` seconds): Wait time before restarting polling after an unexpected exit.

Please ensure your network environment can access Telegram. You may need to configure a proxy using `Settings → Network → Proxy & Dependency Sources → HTTP Proxy`.

## Streaming Output

The Telegram platform supports streaming output. Open `Config`, select the configuration profile used by the Telegram bot, enable `Streaming Output` under `AI → Common Settings → Message Handling`, and click `Save Configuration`.

### Private Chat Streaming

In private chats, AstrBot uses the `sendMessageDraft` API (added in Telegram Bot API v9.3) for streaming output. This displays a "typing" draft preview animation in the chat interface, creating a more natural "typewriter" effect. It avoids issues with the traditional approach such as message flickering, push notification interference, and API edit frequency limits.

### Group Chat Streaming

In group chats, since the `sendMessageDraft` API only supports private chats, AstrBot automatically falls back to the traditional `send_message` + `edit_message_text` approach.

:::warning
`sendMessageDraft` requires `python-telegram-bot>=22.6`.
:::
