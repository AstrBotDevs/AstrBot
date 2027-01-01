<!-- #region welcome -->
Welcome to the AstrBot Plugin Development Guide! We'll walk you through building your first plugin. To follow along, it helps to have a little experience with both of these skills.

1. Programming in Python.
2. Working with Git and GitHub.
<!-- #endregion welcome -->

<!-- #region create -->
## Create a plugin {#create}

If you already have the AstrBot source, **skip the clone step**. Open a terminal in the AstrBot project root. You should see both `main.py` and `pyproject.toml` there.

::: details Need the AstrBot source? Expand for clone instructions
Install Git, then open a terminal where you want to keep the project. Run these commands to download the source and enter the project root.

```sh
git clone https://github.com/AstrBotDevs/AstrBot
cd AstrBot
```
:::

From the project root, create the plugin directory under `data/plugins/`.

```sh
mkdir -p data/plugins/astrbot_plugin_hello
```
<!-- #endregion create -->

<!-- #region files -->
Open your AstrBot project in your favorite editor and find `data/plugins/astrbot_plugin_hello/`. We'll start with two files.

```text
AstrBot/data/plugins/astrbot_plugin_hello/
├── main.py
└── metadata.yaml
```
<!-- #endregion files -->

<!-- #region run -->
## Run and debug {#run}

Local testing requires Python 3.12 or later and uv. From the AstrBot project root, [install the dependencies and start AstrBot](../../deploy/astrbot/cli.md#install-dependencies-and-run).

```sh
uv sync
uv run main.py
```
<!-- #endregion run -->

<!-- #region check -->
Send `/hello` to the bot in your chat app. If your display name is Moon, the bot should reply `Hello, Moon!`.

After editing the code, open **Plugins → Installed** in the WebUI. Click the refresh icon on the plugin card to reload it. If the card says **Failed to load**, check the error, fix it and reload again.
<!-- #endregion check -->

<!-- #region next -->
## Next steps {#next}

You can follow the [minimal example](./guides/simple.md) to add an argument to `/hello`, or jump straight to a topic that interests you.

- [Plugin metadata](./guides/plugin-metadata.md) covers the full `metadata.yaml` structure, supported platforms and version requirements.
- [Handling events](./guides/listen-message-event.md) helps you choose between [commands](./guides/commands.md), [listeners](./guides/listeners.md) and [event hooks](./guides/hooks.md).
- [Send messages](./guides/send-message.md) covers replies with text, images and other content.
- [Plugin configuration](./guides/plugin-config.md) lets users change the greeting in the WebUI.
- [AI](./guides/ai.md) shows how to call a model, run an agent and register tools.
<!-- #endregion next -->

<!-- #region hello-sdk -->
```python
from astrbot_plugin import MessageEvent, Star, on


class HelloPlugin(Star):
    @on.command("hello")
    async def greet(self, event: MessageEvent):
        yield event.plain_result(f"Hello, {event.message.sender.name}!")
```
<!-- #endregion hello-sdk -->

<!-- #region hello-star -->
```python
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Star


class HelloPlugin(Star):
    @filter.command("hello")
    async def greet(self, event: AstrMessageEvent):
        """Greet the sender."""
        yield event.plain_result(f"Hello, {event.get_sender_name()}!")
```
<!-- #endregion hello-star -->
