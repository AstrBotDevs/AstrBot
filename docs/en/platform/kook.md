# Connect to KOOK

## Supported Message Types

> Version v4.19.2

| Message Type | Receive | Send | Remarks                                            |
| ------------ | ------- | ---- | -------------------------------------------------- |
| Text         | Yes     | Yes  | Supports official [kmarkdown] syntax               |
| Image        | Yes     | Yes  | Supports external links; `jpeg`, `gif`, `png` only |
| Audio        | Yes     | Yes  | Supports external links; received voice cards fetch audio on demand and pass it to STT when configured |
| Video        | Yes     | Yes  | Supports external links; `mp4`, `mov` only         |
| File         | Yes     | Yes  | Supports external links                            |
| Card (JSON)  | Yes     | Yes  | Parses text, image groups, files, audio, video, and voice modules on receive; see [Kook Docs - Card Messages] |

Proactive message push: Supported  
Message receiving mode: WebSocket

## Create a Bot on Kook

1. Go to the [Kook Developer Center] and follow these steps:
2. Log in and complete identity verification.
3. Click "Create Application" and customize your Bot's nickname.
4. Enter the application dashboard, select the **Bot** module, and enable **WebSocket connection mode**. Make sure to save the generated **Token**, as you will need it for the subsequent AstrBot configuration.
5. Under the "Bot" page in the left sidebar, click "Invite Link" and set the role permissions (full permissions are recommended to ensure all features work).
6. Copy the invite link, open it in your browser, and add the bot to your desired server.

   ![image](https://files.astrbot.app/docs/source/images/kook/image-1.png)

## Configure in AstrBot

1. Access the AstrBot management panel.
2. Click **Platforms** in the left sidebar.
3. Click `Add Adapter` above the bot list.
4. Select the `kook` adapter.
5. Fill in the configuration fields:
   - ID (id): Any name to identify this specific instance.
   - Enable (enable): Check the box.
   - Bot Token: Paste the Token generated from the [Kook Developer Center].
   - Connection & heartbeat parameters (optional): To tune WebSocket stability, you can adjust `Max Retry Delay` (`kook_max_retry_delay`, default `60`s), `Max Consecutive Failures` (`kook_max_consecutive_failures`, default `5`), `Heartbeat Interval` (`kook_heartbeat_interval`, default `30`s with ±5s jitter), `Heartbeat Timeout` (`kook_heartbeat_timeout`, default `6`s), and `Max Heartbeat Failures` (`kook_max_heartbeat_failures`, default `3`).

6. Click `Save` after filling in the details.
7. Finally, in a Kook server channel (create one first if you haven't), @ the bot and type `/sid`. If the bot responds, the configuration is successful.

[Kook Developer Center]: https://developer.kookapp.cn/app
[kmarkdown]: https://developer.kookapp.cn/doc/kmarkdown
[Kook Docs - Card Messages]: https://developer.kookapp.cn/doc/cardmessage
