<!-- #region intro -->
Keep `metadata.yaml` in the plugin root. AstrBot uses it to identify and load the plugin. The WebUI and marketplace use it to display plugin details. For settings that users can change, such as the greeting, see [Plugin configuration](./plugin-config.md).

## Full example {#example}

This greeting plugin has a settings page and depends on another plugin. For your first plugin, start with the [minimal example](../plugin-new.md#plugin-metadata). Add only the fields you need. In particular, `dependencies` requires installed plugins and `views` requires real files.
<!-- #endregion intro -->

<!-- #region fields -->
## Basic information {#identity}

All four fields below must be nonempty strings. AstrBot lowercases `author` and `name` to form the plugin ID, such as `zhangsan/astrbot_plugin_hello`. Keep both values stable after publishing so that other plugins can find their dependencies.

| Field | Description |
| --- | --- |
| `name` | Plugin package name. Use the `astrbot_plugin_` prefix, lowercase letters, digits and underscores. |
| `author` | Author or organization identifier. |
| `version` | Version of the plugin itself. Use a quoted semantic version such as `"0.1.0"`. |
| `desc` | Description with Markdown support. Use the YAML `\|` indicator for multiple lines. The legacy alias `description` works when `desc` is absent. |
<!-- #endregion fields -->

<!-- #region reference -->
## Display information {#display}

All fields in this section are optional. To localize the display name, short description and description for the WebUI, see [Plugin internationalization](./plugin-i18n.md).

| Field | Type | Description |
| --- | --- | --- |
| `display_name` | String | Name shown in the WebUI and the plugin marketplace. |
| `short_desc` | String | One-line summary for marketplace cards. Defaults to `desc`. |
| `repo` | String | URL of the plugin's GitHub repository. |
| `category` | String | A [marketplace category ID](#categories). |
| `tags` | List of strings | Keywords for marketplace search. |
| `social_link` | String | HTTPS URL for the author's or project's homepage. |
| `contributors` | List of objects | Contributors in display order. Each needs a `name` and may include `contact.email` and `contact.homepage`. With no valid entries, the WebUI shows `author`. |
| `links` | Object | Project links, including `homepage`, `issues`, `documentation`, `community` and `funding`. |

In `links.funding`, supply one HTTPS URL per platform. Supported keys are `github`, `afdian`, `open_collective`, `buy_me_a_coffee`, `patreon` and `ko_fi`. Add additional URLs under `custom` as a list. Only include contact details you want to make public.

For a plugin icon, place a square `logo.png` in the plugin root. The recommended size is 256 × 256 pixels.

![Plugin icon example](https://files.astrbot.app/docs/source/images/plugin/plugin_logo.png)

## Supported platforms {#platforms}

The optional `support_platforms` list contains the adapter IDs to display on the plugin page in the WebUI. If omitted, AstrBot assumes the plugin supports all platforms.

```yaml
support_platforms:
  - telegram
  - discord
```

These IDs correspond to keys in `ADAPTER_NAME_2_TYPE`.

| Adapter ID | Platform or connection method |
| --- | --- |
| `aiocqhttp` | QQ (OneBot v11) |
| `qq_official` | Official QQ Bot (WebSocket) |
| `qq_official_webhook` | Official QQ Bot (Webhook) |
| `telegram` | Telegram |
| `wecom` | WeCom apps and WeChat Customer Service |
| `wecom_ai_bot` | WeCom AI Bot |
| `lark` | Feishu / Lark |
| `dingtalk` | DingTalk |
| `discord` | Discord |
| `slack` | Slack |
| `kook` | KOOK |
| `vocechat` | VoceChat |
| `weixin_official_account` | WeChat Official Account |
| `weixin_oc` | Personal WeChat |
| `satori` | Satori protocol |
| `misskey` | Misskey |
| `line` | LINE |
| `matrix` | Matrix |
| `mattermost` | Mattermost |
| `webchat` | WebChat (AstrBot's built-in chat) |

## AstrBot version range {#astrbot-version}

Use the optional `astrbot_version` field to restrict which AstrBot Core versions can load the plugin. Use a quoted PEP 440 version range without a `v` prefix. For example, `">=4.31"` specifies a minimum version and `">=4.31,<5"` also specifies an upper bound.

```yaml
astrbot_version: ">=4.31,<5"
```

AstrBot blocks loading if the version falls outside the range. You can skip the check during installation by selecting **Ignore Warning and Install** in the WebUI. To read the version at runtime, see [Get the current AstrBot version](./other.md#version).

## Plugin dependencies {#dependencies}

If you rely on another AstrBot plugin, map its `author/name` to a quoted PEP 440 version range under `dependencies`. This example requires version 1.0 or later of the profile plugin, up to but excluding 2.0.

```yaml
dependencies:
  lisi/astrbot_plugin_profile: ">=1,<2"
```

Install and enable dependencies first. AstrBot initializes providers before consumers. Missing, disabled, incompatible or circular dependencies prevent the consumer from loading. Disable active consumers before disabling, removing or installing an incompatible version of a provider.

Declare Python packages separately as described in [Getting started](../plugin-new.md#python-dependencies). To call another plugin's methods, see [Inter-plugin services](./plugin-services.md).

## Plugin views {#views}

The optional `views` list declares pages and message components. The legacy alias `pages` works when `views` is absent.

| Field | Description |
| --- | --- |
| `name` | Required and unique within the plugin. Use letters A–Z or a–z, digits, underscores and hyphens. The entry file is always `views/<name>/index.html`. |
| `target` | Defaults to `plugin_page` (standalone page). Other values are `chat_message` (message component), `chat_workbench` (opened from a message) and `chat_workbench_with_launcher` (also available from the **+** menu). |
| `title`, `description` | Title and description, limited to 200 and 500 characters respectively. |
| `icon` | Icon path relative to the plugin root. |
| `version` | Positive integer identifying the view version. Defaults to `1`. |
| `actions` | Allowed action names, such as `["counter:increment"]`. Standalone pages use the Web API and cannot declare actions. |

The example needs both `views/greeting/index.html` and `views/greeting/icon.svg`. See [Plugin views](./plugin-views/index.md) for the interaction models.

## Marketplace categories {#categories}

Set the optional `category` field to the plugin's main purpose. These are the recommended category IDs. Sources can define their own categories under the [marketplace specification](../../plugin-market/2026-11-25.md#_4-1-marketplace-categories).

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
<!-- #endregion reference -->
