# 插件元数据

<!--@include: ../../_shared/plugin-metadata.md#intro-->

```yaml
name: astrbot_plugin_hello
desc: "An AstrBot plugin for hello"
author: "zhangsan"
version: "0.1.0"

display_name: 问候助手
short_desc: 按昵称向发送者问好。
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
    title: 问候设置
    description: 配置问候语
    icon: views/greeting/icon.svg
    version: 1
```

<!--@include: ../../_shared/plugin-metadata.md#fields-->

## 运行方式和入口 {#runtime}

In-Process 插件和 AstrBot Core 在同一个进程中运行。将 `Star` 子类放在插件根目录的 `main.py` 中即可，无需填写 `schema_version`、`runtime` 或 `capabilities`。参见[最小实例](./simple.md)。

<!--@include: ../../_shared/plugin-metadata.md#reference-->
