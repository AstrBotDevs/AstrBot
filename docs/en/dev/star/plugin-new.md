# Getting started

<!--@include: ../_shared/plugin-new.md#welcome-->

You're reading the **In-Process plugin guide**. These plugins use `astrbot.api` and share a Python process with AstrBot Core.

AstrBot 4.31 introduced a runtime that runs plugins outside Core and lets them request specific permissions. For new plugins, we recommend the [AstrBot Plugin SDK](../sdk-star/plugin-new.md) for better fault isolation and control over access to Core services.

<!--@include: ../_shared/plugin-new.md#create-->

::: details Prefer to start with a GitHub template?
You can use the plugin template in place of the `mkdir` step above.

1. Open the [helloworld plugin template](https://github.com/Soulter/helloworld) and choose **Use this template → Create new repository**.
2. Name the repository `astrbot_plugin_hello` and click **Create repository**.
3. Clone your new repository into the AstrBot project's `data/plugins/` directory.

In the next steps, replace the template files with the examples below.
:::

<!--@include: ../_shared/plugin-new.md#files-->

## Fill in plugin metadata {#plugin-metadata}

Create `metadata.yaml` in the plugin root. Replace `zhangsan` with your author name. Use the plugin directory name as `name`.

```yaml
name: astrbot_plugin_hello
desc: "An AstrBot plugin for hello"
author: "zhangsan"
version: "0.1.0"
```

These four fields identify the plugin. For the full structure, supported platforms, marketplace categories and dependencies, see [Plugin metadata](./guides/plugin-metadata.md).

## Register a command {#command}

Create `main.py` in the same directory and register `/hello` with `@filter.command("hello")`. The `event` argument carries the current message, and `plain_result` creates a text reply.

<!--@include: ../_shared/plugin-new.md#hello-star-->

<!--@include: ../_shared/plugin-new.md#run-->

<!--@include: ../_shared/plugin-new.md#check-->

## Python dependencies {#python-dependencies}

List third-party Python packages in [`requirements.txt`](https://pip.pypa.io/en/stable/reference/requirements-file-format/) in the plugin root. AstrBot installs them with pip. Before publishing, [check the archive and test installation](./plugin-publish.md#package) in a clean environment.

<!--@include: ../_shared/plugin-new.md#next-->
