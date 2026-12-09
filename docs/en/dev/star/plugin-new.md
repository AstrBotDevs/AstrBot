---
outline: deep
---

# AstrBot Plugin Development Guide 🌠

Welcome to the AstrBot Plugin Development Guide! This section will guide you through developing AstrBot plugins. Before we begin, we hope you have the following foundational knowledge:

1. Some experience with Python programming.
2. Some experience with Git and GitHub.

Join our Ddeveloper-only QQ Group: `1039761811`.

## Environment Setup

### Obtain the Plugin Template

1. Open the AstrBot plugin template: [helloworld](https://github.com/Soulter/helloworld)
2. Click `Use this template` in the upper right corner
3. Then click `Create new repository`.
4. Fill in your plugin name in the `Repository name` field. Plugin naming conventions:
   - Recommended to start with `astrbot_plugin_`;
   - Must not contain spaces;
   - Keep all letters lowercase;
   - Keep it concise.
5. Click `Create repository` in the lower right corner.

### Clone the Project Locally

Clone both the AstrBot main project and the plugin repository you just created to your local machine.

```bash
git clone https://github.com/AstrBotDevs/AstrBot
mkdir -p AstrBot/data/plugins
cd AstrBot/data/plugins
git clone <your-plugin-repository-url>
```

Then, use `VSCode` to open the `AstrBot` project. Navigate to the `data/plugins/<your-plugin-name>` directory.

Update the `metadata.yaml` file with your plugin's metadata information.

> [!WARNING]
> Please make sure to modify this file, as AstrBot relies on the `metadata.yaml` file to recognize plugin metadata.

### Set Plugin Logo (Optional)

You can add a `logo.png` file in the plugin directory as the plugin's logo. Please maintain an aspect ratio of 1:1, with a recommended size of 256x256.

![Plugin logo example](https://files.astrbot.app/docs/source/images/plugin/plugin_logo.png)

### Plugin Display Name (Optional)

You can modify (or add) the `display_name` field in the `metadata.yaml` file to serve as the plugin's display name in scenarios like the plugin marketplace, making it easier for users to read.

Plugin display names and descriptions can follow the WebUI language. See [Plugin Internationalization](./guides/plugin-i18n.md).

### Plugin Short Description (Optional)

You can add a `short_desc` field to `metadata.yaml` as the short description shown on plugin marketplace cards. Keep it to a concise one-sentence summary. If it is not provided, cards fall back to `desc`.

```yaml
short_desc: A one-line summary of your plugin.
```

### Bundle Skills with a Plugin (Optional)

Plugins can provide a `skills/` directory. After AstrBot loads the plugin, valid Skills inside that directory are automatically included in the Skill Manager, with their source shown as the plugin.

For multiple Skills, use this structure:

```text
your_plugin/
  metadata.yaml
  main.py
  skills/
    web-search-helper/
      SKILL.md
    report-writer/
      SKILL.md
```

If `skills/` itself is one Skill, you can also place `SKILL.md` directly under it:

```text
your_plugin/
  skills/
    SKILL.md
```

In that case, the Skill name uses the plugin directory name. Plugin-provided Skills are managed by the plugin and appear as read-only sources under `Extensions → Skills` in the WebUI. They can be enabled or disabled, but cannot be deleted or edited from Local Skills. When the plugin is uninstalled or updated, its bundled Skills change with the plugin files.

### Declare Supported Platforms (Optional)

You can add a `support_platforms` field (`list[str]`) to `metadata.yaml` to declare which platform adapters your plugin supports. The WebUI plugin page will display this field.

```yaml
support_platforms:
  - telegram
  - discord
```

The values in `support_platforms` must be keys from `ADAPTER_NAME_2_TYPE`. Currently supported:

- `aiocqhttp`
- `qq_official`
- `qq_official_webhook`
- `telegram`
- `wecom`
- `wecom_ai_bot`
- `lark`
- `dingtalk`
- `discord`
- `slack`
- `kook`
- `vocechat`
- `weixin_official_account`
- `weixin_oc`
- `satori`
- `misskey`
- `line`
- `matrix`
- `mattermost`

### Declare AstrBot Version Range (Optional)

You can add an `astrbot_version` field in `metadata.yaml` to declare the required AstrBot version range for your plugin. The format follows dependency specifiers in `pyproject.toml` (PEP 440), and must not include a `v` prefix.

```yaml
astrbot_version: ">=4.16,<5"
```

Examples:

- `>=4.17.0`
- `>=4.16,<5`
- `~=4.17`

If you only want to declare a minimum version, use:

- `>=4.17.0`

If the current AstrBot version does not satisfy this range, the plugin will be blocked from loading with a compatibility error.
In the WebUI installation flow, you can choose to "Ignore Warning and Install" to bypass this check.

### Recommended Marketplace Categories

Set the optional `category` field in the `metadata.yaml` file at the root of your plugin. Choose one category ID that fits your plugin's main purpose. For example, a general-purpose utility plugin can use the following value.

```yaml
category: utility
```

Once the marketplace index includes this value, users can find your plugin under that category. [Marketplace category format](../plugin-market/2026-11-25.md#_4-1-marketplace-categories)

| ID | Label | Typical plugins |
| --- | --- | --- |
| `utility` | Utility | General utilities and everyday information lookup |
| `ai_context` | AI Conversation | Plugins that modify model context or support conversations, such as knowledge bases, long-term memory, and proactive replies. |
| `entertainment` | Entertainment | General entertainment and chat minigames |
| `game` | Game | Connections to external games |
| `media` | Media | Image, audio, and video processing or generation |
| `productivity` | Productivity | Tasks, calendars, notes, and personal workflows |
| `integration` | Integration | Third-party platforms and services |
| `platform_adapter` | Platform Adapter | Messaging platforms and protocols |
| `provider_adapter` | Provider Adapter | Model, voice, and vector services |
| `other` | Other | Plugins the market source explicitly groups under Other |

### Debugging Plugins

AstrBot uses a runtime plugin injection mechanism. Therefore, when debugging plugins, you need to start the AstrBot main application.

You can use AstrBot's hot reload feature to streamline the development process.

After modifying the plugin code, open `Extensions → Plugins` in the AstrBot WebUI, find your plugin, and click the refresh icon (`Reload Extension`) on its card.

If the plugin fails to load, find its card marked `Failed to load` under `Installed`. After fixing the issue, click the refresh icon on the card to reload it.

### Plugin Dependency Management

If your plugin requires another AstrBot plugin, declare it in `metadata.yaml` under `dependencies`. Use the provider's `author/name` from its own metadata and a quoted PEP 440 version range.

```yaml
dependencies:
  author/provider: ">=1,<2"
```

Install and enable the required plugins before loading the consumer. AstrBot initializes providers first and rejects a consumer when a requirement is missing, disabled, incompatible, or part of a dependency cycle. Disable active consumers before disabling or uninstalling their provider or replacing it with an incompatible release.

For third-party Python libraries, list the packages in the plugin's `requirements.txt` so AstrBot can install them with pip.

> For the complete format of `requirements.txt`, please refer to the [pip official documentation](https://pip.pypa.io/en/stable/reference/requirements-file-format/).

## Plugin services {#plugin-services}

Plugins can expose async methods to other plugins through `ctx.service`.

### Provide a service

Create `contract/<service_name>/__init__.pyi` in the plugin root and include it in the published plugin. AstrBot discovers service names from this directory during plugin loading and reload and stores them in `StarMetadata.services`.

Use lowercase ASCII letters and digits, starting with a letter. Single hyphens may separate parts of the name. For example, `echo`, `echo-me`, and `echo-2` are valid. AstrBot skips directories with names such as `Echo`, `echo_me`, or `echo--me`. Calling `provide()` with a name absent from `StarMetadata.services` raises `ValueError`. If that error escapes `initialize()`, the provider fails to load and its services are left unpublished.

In `contract/echo-me/__init__.pyi`, define exactly one `Protocol` with at least one public `async def` method.

```python
from typing import Protocol

class EchoService(Protocol):
    async def echo(self, text: str) -> str: ...
```

Register an object that implements the declared methods during `initialize()`. AstrBot uses the current plugin as the service owner and publishes the service after initialization succeeds.

```python
from astrbot.api.star import Star

class EchoProvider(Star):
    async def initialize(self) -> None:
        self.context.service.provide("echo-me", self)

    async def echo(self, text: str) -> str:
        return text
```

### Consume a service

Read the provider's `author` and `name` from `metadata.yaml` and join their lowercase values as `author/name`. Use that plugin ID and the service's directory name as separate arguments. For a provider with `author: Team-Alpha` and `name: image-tools`, the call is `await ctx.service.require("team-alpha/image-tools", "echo-me")`.

For editor completion, copy the provider's stub to a directory on your type checker's stub search path. For example, place it at `typings/echo_contract/__init__.pyi` in a Pyright project, then import the type under `TYPE_CHECKING` and cast the handle. The inline directive suppresses Pyright's missing-source warning for this stub-only import.

```python
from typing import TYPE_CHECKING, cast

from astrbot.api.star import Context

if TYPE_CHECKING:
    from echo_contract import EchoService  # pyright: ignore[reportMissingModuleSource]

async def echo_from_provider(ctx: Context, text: str) -> str:
    handle = await ctx.service.require("team-alpha/image-tools", "echo-me")
    service = cast("EchoService", handle)
    return await service.echo(text)
```

`ctx.service.probe("team-alpha/image-tools", "echo-me")` checks whether the service is registered at that moment. `require()` waits up to five seconds by default. Pass `timeout=0` to check immediately. An unavailable service raises `ServiceUnavailableError` from `astrbot.api.star` when the wait expires or immediately during a plugin lifecycle callback. Acquire a new handle after the provider reloads because AstrBot revokes the previous handle.

## Development Principles

Thank you for contributing to the AstrBot ecosystem. Please follow these principles when developing plugins, which are also good programming practices:

- Features must be tested.
- Include comprehensive comments.
- Store persistent data in the `data` directory, not in the plugin's own directory, to prevent data loss when updating/reinstalling the plugin.
- Implement robust error handling mechanisms; don't let a single error crash the plugin.
- Before committing, please use the [ruff](https://docs.astral.sh/ruff/) tool to format your code.
- Do not use the `requests` library for network requests; use asynchronous network request libraries such as `aiohttp` or `httpx`.
- If you're extending functionality for an existing plugin, please prioritize submitting a PR to that plugin rather than creating a separate one (unless the original plugin author has stopped maintaining it).
- If your plugin directly draws on another project's design, feature ideas, or implementation approach, clearly acknowledge the source of inspiration in the README and link to the relevant project.
- If you use, modify, or port code or assets from another project, follow the original project's open-source license and retain copyright and license notices as required by that license.
