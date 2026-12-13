# Unified Webhook Mode

Starting from v4.8.0, AstrBot supports Unified Webhook Mode (unified_webhook_mode). When this mode is enabled, all platform adapters that support it will use the same Webhook callback endpoint, simplifying reverse proxy and domain configuration. You no longer need to configure separate ports, domains, and reverse proxies for each bot adapter.

Platform adapters that support Unified Webhook Mode include:

- Slack Webhook Mode
- WeChat Official Account
- WeCom Application (including WeCom Customer Service)
- WeCom AI Bot
- QQ Official Bot Webhook Mode
- Lark (Webhook mode)
- LINE
- Mattermost (interactive callbacks)

## How to Use Unified Webhook Mode

1. Have a domain (e.g., example.com) and a server with a public IP
2. Configure DNS resolution (e.g., astrbot.example.com)
3. Configure reverse proxy to forward requests from port 80 or 443 of your domain to AstrBot's WebUI port (default is 6185)
4. Go to AstrBot's `Settings → General → Runtime Basics` and set the `Externally Reachable Callback URL` to your configured URL (e.g., https://astrbot.example.com). Click save and wait for restart.

When configuring each platform adapter afterwards, enable `Unified Webhook Mode (unified_webhook_mode)`.

> [!TIP]
> If you are updating a bot adapter configured before v4.8.0, you may not see the `Unified Webhook Mode (unified_webhook_mode)` option. Create a new adapter instance to see it.

![unified_webhook](https://files.astrbot.app/docs/source/images/use/unified-webhook-config.png)

Once this mode is enabled, AstrBot will generate a unique Webhook callback URL for you. You just need to fill this URL into each platform's callback address field.

![unified_webhook](https://files.astrbot.app/docs/source/images/use/unified-webhook.png)
