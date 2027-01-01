# Getting started

<!--@include: ../_shared/plugin-new.md#welcome-->

You're reading the **AstrBot Plugin SDK guide**. We recommend the SDK for new plugins on AstrBot 4.31 and later. SDK plugins run in a separate process from Core.

<!--@include: ../_shared/plugin-new.md#create-->

<!--@include: ../_shared/plugin-new.md#files-->

## Fill in plugin metadata {#plugin-metadata}

Create `metadata.yaml` in the plugin directory. Replace `zhangsan` with your author name. AstrBot recognizes an SDK plugin by `schema_version: 2` and `runtime.api: sdk`. The entry point `main:HelloPlugin` refers to the `HelloPlugin` class in `main.py`.

```yaml
schema_version: 2
name: astrbot_plugin_hello
desc: "An AstrBot plugin for hello"
author: "zhangsan"
version: "0.1.0"

runtime:
  api: sdk
  entrypoint: main:HelloPlugin

capabilities: {}
```

This command needs no extra permissions. See [Plugin metadata](./guides/plugin-metadata.md) for the full structure and permission declarations.

## Register a command {#command}

Create `main.py` in the same directory. Use `@on.command("hello")` to register `/hello`. The `event` argument carries a snapshot of the message, and `plain_result` creates a text reply.

<!--@include: ../_shared/plugin-new.md#hello-sdk-->

<!--@include: ../_shared/plugin-new.md#run-->

On startup, AstrBot scans `data/plugins/`, prepares the Python environment for SDK plugins and starts a local Runner. In the WebUI, open **Plugins → Installed** and check that `astrbot_plugin_hello` has loaded.

<!--@include: ../_shared/plugin-new.md#check-->

## Python dependencies {#python-dependencies}

AstrBot provides the SDK used in this example. For third-party packages, create `requirements.txt` in the plugin root and list one dependency per line. AstrBot installs them in an isolated Python environment. If the plugin already has a nonempty `project.dependencies` list in `pyproject.toml`, AstrBot uses only that list. Before publishing, [package and test the plugin](./plugin-publish.md#package).

<!--@include: ../_shared/plugin-new.md#next-->
