# Plugin metadata

<!--@include: ../../_shared/plugin-metadata.md#intro-->

```yaml
schema_version: 2
name: astrbot_plugin_hello
desc: "An AstrBot plugin for hello"
author: "zhangsan"
version: "0.1.0"

runtime:
  api: sdk
  entrypoint: main:HelloPlugin
  language: python

capabilities:
  required:
    - id: message.wait
  optional:
    - id: message.send
      scope: {}

display_name: Greeting Assistant
short_desc: Greet the sender by name.
repo: https://github.com/zhangsan/astrbot_plugin_hello
category: utility
tags: [hello, greeting]
social_link: https://github.com/zhangsan
support_platforms: [telegram, discord]
astrbot_version: ">=4.31,<5"
dependencies:
  lisi/astrbot_plugin_profile: ">=1,<2"

contributors:
  - name: Alice
    contact:
      email: plugins@example.org
      homepage: https://alice.example.org
  - name: Bob
links:
  homepage: https://example.org/plugin
  issues: https://github.com/zhangsan/astrbot_plugin_hello/issues
  documentation: https://example.org/docs
  community: https://example.org/community
  funding:
    github: https://github.com/sponsors/zhangsan
    afdian: https://afdian.com/a/zhangsan
    open_collective: https://opencollective.com/your-project
    buy_me_a_coffee: https://buymeacoffee.com/zhangsan
    patreon: https://www.patreon.com/zhangsan
    ko_fi: https://ko-fi.com/zhangsan
    custom:
      - https://example.org/support

views:
  - name: greeting
    target: plugin_page
    title: Greeting settings
    description: Customize the greeting
    icon: views/greeting/icon.svg
    version: 1
```

<!--@include: ../../_shared/plugin-metadata.md#fields-->

The SDK requires `name` to be a valid Python identifier. Hyphens and Python keywords are invalid.

The SDK also accepts an optional `i18n` object. To translate WebUI text, supply locale files under `.astrbot-plugin/i18n/` as described in [Plugin internationalization](./plugin-i18n.md).

## Runtime and entry point {#runtime}

| Field | Required | Description |
| --- | --- | --- |
| `schema_version` | Yes | Integer `2`, the metadata format version. |
| `runtime.api` | Yes | Must be `sdk`. AstrBot uses it together with `schema_version` to identify SDK plugins. |
| `runtime.entrypoint` | Yes | Use `<module>:<class>`. The value `main:HelloPlugin` points to the `HelloPlugin` class in the plugin's root `main.py`. |
| `runtime.language` | No | Defaults to `python`. Only the Python Runner is currently available. |

The `runtime` object accepts only the three keys above. After renaming your class or module, update `runtime.entrypoint` and reload the plugin in the WebUI. For example, if you define `class Main(Star)` in `main.py`, use `main:Main`.

## Capabilities {#capabilities}

Ordinary command replies need no additional permissions. Omit `capabilities` or set `capabilities: {}`. To request permissions, replace the empty object with a block like the one above. Declare each ID only once.

- `required` lists mandatory permissions. This example needs `message.wait` to [wait for a reply](./session-control.md). Without that grant, the plugin cannot load.
- `optional` lists permissions the plugin can run without. Check `self.context.capabilities.has("message.send")` before [sending a proactive message](./send-message.md).
- Each item requires an `id`. The optional `scope` object defaults to `{}`. For example, `scope.targets` for `plugin.reload` can list target plugin IDs, but the host still controls which targets the plugin may reload.

### Capability table {#capability-list}

Request only the capabilities you use. AstrBot grants `assets.transfer`, `storage.kv`, `session.locale` and `models.inspect` by default. Use `self.context.capabilities.has("message.send")` to check a grant. To inspect its scope, get `grant = self.context.capabilities.get("plugin.reload")` and read `grant.scope` if the result is not `None`.

| Task | Capability ID |
| --- | --- |
| [Listen for ordinary messages](./listeners.md) | `message.receive` |
| [Send proactive or immediate messages](./send-message.md#proactive), [wait for replies](./session-control.md) | `message.send`, `message.wait` |
| [Observe and modify outgoing messages](./hooks.md) | `message.observe`, `message.modify` |
| [Observe model and tool calls, modify writable content](./hooks.md) | `llm.observe`, `llm.modify` |
| [Inspect models, generate replies and make decisions](./ai/models.md) | `models.inspect`, `models.chat`, `models.decision` |
| [Transcribe, synthesize speech, embed and rerank](./ai/models.md) | `models.transcribe`, `models.synthesize`, `models.embed`, `models.rerank` |
| [Run agents](./ai/agent.md), [register tools](./ai/tools.md), [provide skills](./ai/skill.md) | `agent.run`, `llm.tool.register`, `skill.provide` |
| [Read and update conversations](./ai/conversations.md), [read personas](./ai/other.md) | `conversation.read`, `conversation.write`, `persona.read` |
| [Transfer assets](./send-message.md#assets), [store data](./storage.md), [read the session locale](./plugin-i18n.md) | `assets.transfer`, `storage.kv`, `session.locale` |
| [Render images](./html-to-pic.md), [register web routes](./plugin-views/web-api.md) | `render.image`, `web.route` |
| [Provide and call services](./plugin-services.md) | `service.provide`, `service.call` |
| [Inspect plugins](./other.md#plugins), reload authorized targets | `plugin.inspect`, `plugin.reload` |

Each row lists the capabilities in the same order as the operations. For example, waiting for a reply takes `message.wait` alone. To send a prompt first and then wait for the answer, you also need `message.send`.

<!--@include: ../../_shared/plugin-metadata.md#reference-->
