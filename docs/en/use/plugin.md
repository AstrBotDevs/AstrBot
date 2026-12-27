---
outline: deep
---

# AstrBot Plugins {#astrbot-star}

Plugins are extensions that add features to AstrBot. They can introduce chat commands, connect external services, or give AI agents new tools without requiring changes to AstrBot itself.

For example, if you want your bot to check the weather, subscribe to updates, generate images, or interact with a service in chat, look for a suitable plugin in the market. **Using plugins usually requires no programming. Writing or modifying a plugin does.**

This guide starts with installation and everyday use. If you want to build a plugin, go to the [Plugin Development Guide](../dev/star/plugin-new.md).

## What are plugins, and what can they do?

AstrBot handles the basics: receiving messages, connecting models, and managing conversations. Plugins use AstrBot's APIs to add functionality to these workflows. In development documentation and code, plugins are also called **Stars**.

| Capability | How it works and examples |
| --- | --- |
| Chat commands | A specific command triggers a feature, such as retrieving information, generating content, or performing an administration task. Each plugin defines its command names and arguments. |
| AI tools | An agent can call tools to perform tasks such as retrieving data from a service. Users describe their needs in natural language, and the model decides whether to call a tool. |
| Message processing | Plugins listen for messages or other events, respond to matching content, or modify AI requests and responses. |
| External integrations | Plugins connect third-party APIs, databases, or business systems. Some require an API key, account, or service URL. |
| Management pages and skills | Plugins can provide their own WebUI pages and bundle Skills that guide agents through particular tasks. |

These are capabilities of the plugin system; **individual plugins do not necessarily provide all of them**. Check the author's documentation for features, supported platforms, model requirements, and configuration.

::: tip Do all plugins need AI?
Command and message-processing plugins do not necessarily need an AI model. Plugins that provide AI tools typically require a model that supports tool calling and a persona that allows the relevant tools. Installing a plugin does not make every feature participate in every conversation automatically.
:::

## Getting started: install your first plugin

For your first plugin, use the plugin market and follow the complete workflow below.

### 1. Open the plugin market

In the AstrBot WebUI, select **Extensions** in the sidebar, open the **Plugins** tab, and switch to **AstrBot Plugin Market**.

- **Installed**: manage plugins installed in this AstrBot instance.
- **AstrBot Plugin Market**: browse, search for, and install plugins.

The same workspace has **Skills**, **MCP Servers**, and **Handlers** tabs for skills, MCP servers, and registered commands, tools, and other handlers.

### 2. Choose a suitable plugin

Search by plugin name or a keyword describing the feature you want. The **Category** dropdown has moved to a row of category filters above the plugin list. Select a category to filter the list. Each category shows its plugin count. If the current market source has no usable categories, the row shows only **All** and the total plugin count. If the row overflows, scroll horizontally or select the arrow to expand it. Open a plugin's details and check:

- **Features and usage**: whether it meets your needs and whether you use it through commands, natural language, or another trigger.
- **Supported platforms**: whether it works with your messaging platform. Some features depend on platform-specific APIs.
- **AstrBot version requirements**: whether your installed version is compatible.
- **Configuration and dependencies**: whether it needs an API key, external service, additional program, or particular deployment environment.

If the description is incomplete, click the GitHub icon on the market card to open the repository and read its README and usage documentation. Stars, downloads, and update dates can help you browse, but they do not replace compatibility checks or usage instructions.

Click a card to open its details. The former **Documentation** section is now under **Overview**. Select **Plugin Handlers** to see commands, tools, and hooks, or **Changelog** to review version changes. Tabs without content are hidden. If the overview or changelog fails to load, select **Retry** to reload that document. Select **Back to Installed** or **Back to Plugin Market** to return to the list.

On the **Info** tab, click a contributor’s name to visit their public homepage or the envelope icon to send email when available. If no contributors are listed, **Author** shows the publisher. If the plugin provides one link, click its domain in the summary. Multiple links appear under **Related links**. Funding links appear separately.

### 3. Install and check that it loads

Select **Install** on the plugin card, check the source, and select **Next**. AstrBot downloads and stages the package, then shows the plugin name and version in the same dialog.

For local SDK plugins, select **Show permission IDs** to inspect the capability IDs behind the requested permissions. For in-process plugins, the dialog explains that the plugin can access Core APIs and data directly.

![Local SDK plugin permissions](./images/plugin-permissions-en.png)

The dialog groups SDK permissions under **Special permissions** and **Basic permissions**. The list is read-only. Select **Back** to change the source or **Install** to proceed.

- **Special permissions** list actions that can affect other plugins. For example, you can install a plugin that requires `plugin.reload` even when the host allows no reload targets. Installation leaves the list of allowed targets unchanged.
- **Basic permissions** include plugin storage, attachment transfers, reply language lookup (`session.locale`), and **View model providers** (`models.inspect`) by default. The last permission lets a plugin read provider and model metadata. It grants no access to credentials or conversation content and cannot be used to run a model.

To generate a reply, whether streamed or sent in full, a plugin must request **Generate chat replies** (`models.chat`). Embeddings, reranking, speech recognition, speech synthesis, and decision models each require a separate permission. Model calls may incur charges.

A plugin can declare other basic permissions. For example, `persona.read` lets it read each persona’s system prompt and see which persona a session uses. With `llm.modify`, a plugin can edit model requests, responses and tool results, and add or remove its own system instructions.

AstrBot waits for confirmation before installing dependencies or starting the plugin. Going back, cancelling, or leaving the decision unanswered for ten minutes discards the staged package.

AstrBot installs the SDK and dependencies for local SDK plugins. By default, the SDK version matches Core's. The first installation may need network access to download packages missing from the local cache. After installation, check **Installed** for loading errors.

At startup or during a full reload, AstrBot can group local Python SDK plugins that have compatible dependencies and request only basic permissions. Up to five plugins share a Runner process and Python virtual environment. If one plugin blocks the event loop or crashes the process, the others in its group are affected. A plugin installed, updated, or reloaded individually starts in a dedicated Runner.

**Skills and plugin pages.** A local SDK plugin that declares the basic permission `skill.provide` can supply agent instructions and supporting files. Review the author before installing. These instructions can affect the agent’s decisions. Synchronizing a script does not execute it or grant permission to run it. Core reads local Skills and pages directly from the installation.

For an external Runner, also allow `skill.provide` in the slot’s `capabilities` in `data/config/sdk_bridge_external.json`. Use the matching SDK on the Runner. Core synchronizes authorized Skills when the Runner connects and fetches page files on first use. Reconnect after editing the files. Core checks content digests, reuses unchanged files and removes obsolete ones after a successful sync.

**SDK files on the host.** Core stores uploads under `data/sdk_assets/<author>/<name>/`. For example, the plugin `alice/weather` uses `data/sdk_assets/alice/weather/`.

- `.resources/` holds cached Skills and page files for each external Runner slot. The cache has no time-based expiry. Uninstalling a slot clears its cache and leaves the remote files intact.
- `.history/` holds attachments retained for conversation history. Removing plugin data preserves these files. Keep existing attachments from older versions in place so historical references still work.

If the plugin card is marked **Failed to load**, read the error on the card and follow the [troubleshooting advice](#troubleshooting).

### 4. Configure the plugin

If configuration is required, open **Installed**, click **Configure** at the bottom right of the plugin card, fill in the parameters described by its author, and save. External integrations may need an API key, service URL, or subscription target.

Skip this step if the plugin has no additional settings. Credentials requested by a plugin belong in its configuration, rather than unrelated model settings.

### 5. Try its simplest feature

On a messaging platform connected to AstrBot, follow the plugin's instructions to test a basic feature:

- **Command plugins**: send the documented command and arguments. Send `/help` to see currently enabled commands, or manage them under **Extensions → Handlers → Command**.
- **AI tool plugins**: describe your request to the bot. Check that the current model supports tool calling and that the current persona allows the tool.
- **Event-based plugins**: trigger the documented event, such as sending a message that matches a rule.

::: info Command prefixes
Examples here use the default `/` prefix. If you changed the wake prefix to `!`, use `!help` and the corresponding prefix for plugin commands. Some commands require AstrBot administrator permissions; check the plugin documentation and command management settings.
:::

## The plugin market

The market is a place to discover and install community plugins. Installed plugins are managed on the **Installed** page; they run in your AstrBot environment, rather than in the market.

The market provides search and sorting. Category options come from the selected market source. Beginners can usually use the **default plugin source**. If needed, use plugin source management to add or switch custom sources. A source determines the plugin list you browse; adding a source does not install all its plugins.

When browsing the [AstrBot Cloud Plugin Marketplace](https://cloud.astrbot.app), click **Install to AstrBot** to open your WebUI and confirm installation; if that plugin source has not been added yet, the WebUI prompts you to confirm adding it first.

::: warning Understand the source before installing
Install plugins from sources you trust. Inclusion in the market does not guarantee stability or security. In-process plugins share Core's Python environment. Each local SDK group keeps its Python packages separate from Core and other groups. Plugins can still access files and networks allowed by the operating system. Agent local isolation settings apply to agent execution and do not automatically restrict plugin code.
:::

For authors, **Submit My Extension** at the bottom of the market opens the [AstrBot Cloud publishing page](https://cloud.astrbot.app/publish). See [Publishing Plugins](../dev/star/plugin-publish.md) for the full process.

## Install from a repository or file

You can manually install a plugin that is not listed in the market, or a specific package supplied by its author. Click the **Install (+)** button in the lower-right corner of the installed plugins or market page.

The WebUI blocks installation when the plugin's declared AstrBot version range excludes your current version. The market card shows **Incompatible version** in place of **Install**. For repository links and ZIP uploads, the WebUI shows the required version after reading the plugin metadata.

### Install from a URL

1. Select **Install from URL**.
2. Enter the plugin's Git repository URL supplied by its author, such as `https://github.com/author/plugin-repository`.
3. Check the source and select **Next**. Review the plugin details, select **Install**, and check its status on the **Installed** page.

Use the code repository URL, rather than a tutorial, a WebUI address, or an arbitrary webpage.

### Install from a file

1. Obtain the plugin's `.zip` package from its author.
2. Select **Install from File**, choose the ZIP, and select **Next**. Review the plugin details and select **Install**.
3. Check that it loads, then configure and use it as documented.

The archive must contain a complete AstrBot plugin. A standalone Python file, MCP configuration, or Skills archive is not a plugin installation package. Installing from a file also does not guarantee offline operation: installing dependencies or accessing external services may still require network access.

## Configuration and management

### Plugin settings and availability

The following settings control different things:

| Location | What it controls |
| --- | --- |
| Extensions → Plugins → Installed → Configure | The plugin's own parameters, such as service URLs, credentials, and feature switches. These are typically shared across the AstrBot instance; a plugin may implement more specific settings itself. |
| Config → select a profile → Plugin | Which plugins that profile can use. By default, it uses all plugins that have not been closed; you can select a subset. Save the profile after changes. |
| The persona's capabilities settings | Which tools and skills the current persona can use. For plugins with AI tools, check that the relevant tool is allowed here. |
| Extensions → Handlers | Registered commands, function tools, and other handlers. Commands can have their own enabled state, name, and permission settings. |

**Extensions → Handlers → Function Tools** lists tools provided by plugins. The profile's AI capability settings control Agent runtime tools such as web search. View MCP servers and their tools under **Extensions → MCP Servers**.

**First check that the plugin is open, then check the profile and persona used by the current conversation.** Selecting a closed plugin in a profile does not open it. If you route platforms or conversations to different profiles, edit the one that actually applies.

### Check plugin runtime status

Open a plugin under **Plugins → Installed** and select **Info**. The **Runtime** row is collapsed by default and refreshes every five seconds. Expand it to view call counts and versions or to refresh manually. If the badge says **Unhealthy**, expand the row to see whether the plugin failed to load, is waiting to reconnect, or has an open circuit.

![Plugin runtime status and SDK versions](./images/plugin-runtime-en.png)

At startup, AstrBot loads SDK plugins in the background. The dashboard and unrelated plugins can start while a plugin is still loading. **Waiting for connection** means the external Runner has yet to connect. **Waiting for dependencies** means the plugin needs other plugins to be ready. In either case, the plugin starts automatically once the wait is over.

If a plugin is waiting or shows **Starting**, wait for **Healthy** before sending commands. AstrBot does not queue or replay messages for plugins that are still starting.

- **In progress** counts unfinished calls. The page shows up to five of the longest running calls. Elapsed time includes waits between generator yields. Search the logs for a call ID to investigate.
- **Failed** and **Cancelled** are counted separately. Automatic restarts and reconnections preserve the counts. Reloading the plugin resets them. The last error includes the error category, time, and call identifiers when available.
- **SDK plugins** also show the SDK package and RPC protocol versions from the Runner’s last successful connection, along with the latest heartbeat. If an external Runner disconnects, check its process and network. If the circuit opens after repeated failures, check the logs before reloading the plugin.

The **SDK versions supported by Core** field currently shows `>=0.0.1a1,<1.0`. When the Runner connects, it reports the SDK package version it loaded. If that version falls outside the Core range, AstrBot logs a warning and still tries to start the plugin. An incompatible RPC protocol or an invalid version format prevents startup.

Core requires **RPC v2**. If your external Runner still uses v1, upgrade `astrbot-plugin-sdk` in its environment and restart the Runner. A v1 Runner fails the handshake even if its package version falls within the supported range.

### Update, reload, close, or delete

On the **Installed** page, you can:

| Action | When to use it |
| --- | --- |
| Update | Click **Update to** followed by the target version at the bottom of the card, then click **Confirm Update**. The dialog shows the target version's changelog when the marketplace provides one. To update all eligible plugins together, choose **Update All Plugins**. The confirmation button shows progress while the update runs. Back up configuration and data for important plugins. |
| Reload | Load the existing code again, for example after fixing dependencies or editing code. Reloading does not download a new version. |
| Open / Close plugin | Use the switch at the top right of the card to activate or stop the plugin. Close it when you temporarily do not need it, keeping its files for later use. |
| Handlers | Inspect the commands, tools, and other handlers registered by the plugin. |
| Delete | Uninstall a plugin. The dialog lets you separately choose whether to also delete its configuration and persistent data. |

Plugins with an available update are listed first so you can handle them before anything else; they return to their original position once updated.

Disabled local plugins stay disabled across updates and restarts. This also applies when an update changes the entry point or switches from in-process to SDK execution, provided the installation directory, author, and plugin name stay the same. Until you enable the plugin, AstrBot defers importing in-process plugins with complete metadata and skips Runner startup for disabled SDK plugins.

Local SDK updates require confirmation for new permissions, scope changes, or optional permissions that become required. You can skip individual plugins during batch updates. The old version continues running while AstrBot prepares the new dependencies. If calls are still active at switch time, retry when the plugin is idle. If the new version fails to load, AstrBot attempts to restore the original version and settings.

The **Also delete plugin configuration file** and **Also delete plugin persistent data** options are independent. By default, AstrBot keeps both settings and data.

- If you delete persistent data, AstrBot removes the plugin’s local data, key-value records, and uploaded attachments. It keeps copies used by conversation history.
- If the plugin uses an external Runner, uninstalling only unregisters it from Core. Deleting data affects only data stored by Core. The Runner keeps its files.
- Local SDK plugins use `data/plugin_data/<installation-directory>/`. AstrBot moves legacy data only when it can verify the owner and the destination does not exist. If both directories contain data, AstrBot keeps both and logs a warning.
- If a nonempty destination matches the old `author_name` pattern and has no ownership record, AstrBot stops loading that plugin. Back up the directory and move it aside, reload the plugin to create its new directory, then verify and restore only files that belong to it.

If other active plugins declare a dependency on a plugin, close those dependent plugins first before closing, deleting, or updating that provider plugin to an incompatible version.

## Plugins, MCP, and Skills

| Extension | Main purpose | Learn more |
| --- | --- | --- |
| Plugins | Python extensions integrated into AstrBot's message and AI workflows, with commands, tools, event handlers, pages, and more. | This page and the [Plugin Development Guide](../dev/star/plugin-new.md) |
| MCP | Connect independent tool services through the MCP protocol so models can call their tools. | [MCP](./mcp.md) |
| Skills | Provide task instructions, workflows, reference materials, and scripts to guide an agent. | [Skills](./skills.md) |

They can work together. A plugin may provide tools and bundle a Skill explaining how to use them. Plugin-bundled Skills appear under **Extensions → Skills** and can be enabled or disabled. Their files are managed by the plugin and cannot be edited or deleted directly through the local Skills page.

## Troubleshooting

### Installation fails, or the market does not load

Read the error and logs in the installation dialog. For download timeouts or connection failures, check whether **the device or container running AstrBot** can reach the plugin source, code repository, and dependency download services. Access from your browser does not prove that AstrBot's environment can reach them.

For URL installations, check the repository address. For file installations, check that the ZIP is complete. If a version incompatibility warning appears, check the requirements and choose compatible AstrBot and plugin versions.

### A plugin fails to load

The **Failed to Load Plugins** panel at the top of **Installed** lists the affected plugins and their errors. You can also read the error on a card marked **Failed to load** or open **Data & Logs → Logs** for details.

- If a **local SDK plugin** reports a missing Python package, check that AstrBot can reach the package source. Installing a package in Core's environment does not make it available to the plugin. If the author omitted a dependency, ask them to add it and reload the updated plugin.
- If an **in-process plugin** reports a missing Python package, follow the plugin's instructions to install it in the environment running AstrBot. You can use the Pip installation option on the logs page. For Docker deployments, install it inside the container.
- **Missing or incompatible AstrBot plugin dependency**: the plugin declares a dependency on another AstrBot plugin in `metadata.yaml`, and that dependency is missing, closed, outside the required version range, or part of a dependency cycle. Install and open a compatible version of the dependency, then reload the plugin.
- **Missing external program or service**: configure the required program, account, or service according to the plugin documentation.
- **Code errors or incompatible versions**: check the plugin and AstrBot versions, review known issues, and contact the author if necessary.

Open the plugin card’s **…** menu and choose **Update to** the available version or **Reinstall**. If you resolved the issue locally, click **Reload** to try again.

### Installation succeeds, but the bot does not respond

Check in this order:

1. The plugin is open and has no loading errors.
2. The profile applied to the current conversation allows it.
3. Its parameters are complete and any external service is available.
4. The command name, prefix, arguments, platform, and permissions match the instructions.
5. For AI tools, the current model supports tool calling and the current persona allows the relevant tools.

Not every plugin has chat commands, and the model does not call every available tool for every message. Start with the author's simplest example before trying more complex requests.

### How do I report a problem?

Use the plugin repository's Issues page or the author's stated support channel. Include the AstrBot version, plugin version, messaging platform, deployment method, reproduction steps, and relevant error logs. Do not publish API keys, tokens, or other credentials.

## Develop your own plugin

If existing plugins do not meet your needs, you can build one in Python. Basic Python and Git / GitHub experience is recommended. Follow this learning path:

1. **Create a project**: follow the [Plugin Development Guide](../dev/star/plugin-new.md) and create a repository from the [helloworld template](https://github.com/Soulter/helloworld). An `astrbot_plugin_` name prefix is recommended.
2. **Set up development**: place the repository in AstrBot's `data/plugins/<plugin-directory>/` and fill in `metadata.yaml` so AstrBot can identify its name, version, author, and other metadata.
3. **Build a minimal feature**: start with a command that receives a message and replies. See [Message Event Listening](../dev/star/guides/listen-message-event.md) and [Sending Messages](../dev/star/guides/send-message.md), then test with your bot.
4. **Add capabilities gradually**: introduce [AI tools and model interaction](../dev/star/guides/ai.md), [plugin configuration](../dev/star/guides/plugin-config.md), [data storage](../dev/star/guides/storage.md), or [plugin pages](../dev/star/guides/plugin-views/plugin-page.md) as needed. Reload through the WebUI after code changes.
5. **Document usage**: describe features, installation, commands or tools, configuration, dependencies, supported platforms, and version requirements in the README. Declare required Python dependencies and complete the plugin metadata.
6. **Publish**: push the code to GitHub and follow the [publishing guide](../dev/star/plugin-publish.md) to submit through [AstrBot Cloud](https://cloud.astrbot.app/publish). Publishing requires an AstrBot Cloud account.

The development guide covers environment setup and API usage in detail. For a first plugin, get a simple command working before adding configuration, tools, or external services; this makes problems easier to diagnose.
