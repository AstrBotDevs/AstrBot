# Plugin metadata

<!--@include: ../../_shared/plugin-metadata.md#intro-->

```yaml
name: astrbot_plugin_hello
desc: "An AstrBot plugin for hello"
author: "zhangsan"
version: "0.1.0"

display_name: Greeting Assistant
short_desc: Greet the sender by name.
repo: https://github.com/zhangsan/astrbot_plugin_hello
category: utility
tags: [hello, greeting]
social_link: https://github.com/zhangsan
support_platforms: [telegram, discord]
astrbot_version: ">=4.16,<5"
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

## Runtime and entry point {#runtime}

In-Process plugins run in the same process as AstrBot Core. Define your `Star` subclass in `main.py` in the plugin root. Omit `schema_version`, `runtime` and `capabilities`. See the [minimal example](./simple.md).

<!--@include: ../../_shared/plugin-metadata.md#reference-->
