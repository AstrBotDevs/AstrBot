# Getting started

<!--@include: ../_shared/plugin-new.md#welcome-->

You're reading the **AstrBot Plugin SDK guide**. We recommend the SDK for new plugins on AstrBot 4.31 and later. SDK plugins run in a separate process from Core. You'll use Astr CLI (`astr`) to create and test a plugin.

## Create a plugin {#create}

Prepare an AstrBot test instance with SDK support, Astr CLI, Python 3.12 or later and uv. If needed, install Python and uv with `astr component install python` and `astr component install uv`.

Replace `zhangsan` with your author name. You can also run `astr dev plugin init` to enter the project and author names interactively and select the `command` preset.

```sh
astr dev plugin init hello --yes --preset command --author zhangsan
cd astrbot-plugin-hello
```

::: details Other presets
| `--preset` | Generated example | Extra permission |
| --- | --- | --- |
| `command` (default) | Greet the sender on `/hello` | None |
| `tool` | Register a `roll_dice` tool | `llm.tool.register` |
| `hook` | Log model information on a model request | `llm.observe` |
| `minimal` | A minimal loadable `Star` subclass | None |
:::

The command creates a project under the current directory. During development, you can keep it outside the AstrBot installation.

```text
astrbot-plugin-hello/
├── main.py
├── metadata.yaml
├── pyproject.toml
├── README.md
└── .gitignore
```

## Fill in plugin metadata {#plugin-metadata}

Open the generated `metadata.yaml`. AstrBot recognizes an SDK plugin by `schema_version: 2` and `runtime.api: sdk`. The entry point `main:HelloPlugin` refers to the `HelloPlugin` class in `main.py`. Update it if you rename the file or the class.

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

The template already registers `/hello` in `main.py`. The `event` argument carries the current message, and `plain_result` creates a text reply.

<!--@include: ../_shared/plugin-new.md#hello-sdk-->

## Run and debug {#run}

From the plugin directory, use `check` to inspect metadata, the entry point, decorators, permissions and dependencies without executing the plugin. Once the checks pass, start the local Runner with `run`.

```sh
astr dev plugin check
astr dev plugin run
```

1. When you see `listening at ws://127.0.0.1:6196`, keep the terminal running.
2. In the WebUI of an AstrBot instance running on the same machine, open **Plugins**, click **+** and select **Remote Plugin**.
3. Enter `ws://127.0.0.1:6196` under **Forward connection**, connect and confirm the requested permissions.

<!--@include: ../_shared/plugin-new.md#check-->

After editing code, press `Ctrl+C` to stop the Runner and run `astr dev plugin run` again. Use just one installation per plugin ID on each instance to avoid loading a local copy alongside a remote Runner.

::: details Ports, authentication and managed instances
- Use `--port 6200` to change the port and update the WebUI connection address to match.
- For authentication, set `ASTRBOT_RUNNER_TOKEN` before starting the Runner and enter the same token in Core.
- Find the instance ID with `astr instance list`. Pass `--instance <id>` and follow the prompts to register the plugin, grant permissions and restart the managed instance.
:::

## Python dependencies {#python-dependencies}

List third-party packages in `project.dependencies` in `pyproject.toml`. The `run` command installs them in an isolated virtual environment and runs your plugin there. To build a ZIP archive, see [Publish a plugin](./plugin-publish.md#package).

<!--@include: ../_shared/plugin-new.md#next-->
