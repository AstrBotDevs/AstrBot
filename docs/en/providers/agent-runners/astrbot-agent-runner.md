# Built-in Agent Runner

By default, AstrBot uses the built-in Agent Runner as the default executor. You don't need to configure anything to use AstrBot's powerful built-in Agent Runner.

![image](https://files.astrbot.app/docs/source/images/astrbot-agent-runner/image.png)

With the built-in Agent Runner, you can use AstrBot's [MCP Server](../../use/mcp.md), [Knowledge Base](../../use/knowledge-base.md), [Web Search](../../use/websearch.md), and persona features.

## Group mentions during a turn

Open **Config**, select the group's profile, then go to **AI → Other Settings → New group mentions during a turn**. By default, any group member can mention the bot to add to the active turn. Select **Allow only the initiating member to follow up** to queue mentions from other members, or **Queue each mention separately** to start a new turn even for the same sender. Queued mentions keep the original message and quoted content and use the same conversation history.
