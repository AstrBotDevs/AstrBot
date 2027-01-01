# 开始

<!--@include: ../_shared/plugin-new.md#welcome-->

你正在阅读 **AstrBot Plugin SDK 开发指南**。从 AstrBot 4.31 开始，我们推荐使用 SDK 开发新插件。SDK 插件在独立于 AstrBot Core 的进程中运行。本页会用 Astr CLI（`astr`）创建和调试插件。

## 创建插件 {#create}

请先准备一个支持 SDK 的 AstrBot 测试实例，并安装 Astr CLI、Python 3.12 或更高版本和 uv。如果你还没有安装 Python 或 uv，可以用 `astr component install python` 和 `astr component install uv` 安装。

我们先用 `command` 预设创建一个名为 `hello` 的插件。打开终端，进入你平时存放项目的目录，运行下面的命令。记得把 `zhangsan` 换成你的名字。

```sh
astr dev plugin init hello --yes --preset command --author zhangsan
cd astrbot-plugin-hello
```

如果你更喜欢一步步填写，也可以直接运行 `astr dev plugin init`，跟着提示选择项目名称、作者和预设。

::: details 还有哪些预设可以选？
| `--preset` | 生成的示例 | 额外权限 |
| --- | --- | --- |
| `command`（默认） | 发送 `/hello` 获得问候 | 无 |
| `tool` | 注册 `roll_dice` 掷骰子工具 | `llm.tool.register` |
| `hook` | 在模型请求时记录模型信息 | `llm.observe` |
| `minimal` | 一个可加载的最小 `Star` 子类 | 无 |
:::

打开刚刚创建的 `astrbot-plugin-hello` 目录，你会看到下面这些文件。开发时，这个目录可以放在 AstrBot 安装目录之外。

```text
astrbot-plugin-hello/
├── main.py
├── metadata.yaml
├── pyproject.toml
├── README.md
└── .gitignore
```

## 填写插件元数据 {#plugin-metadata}

打开脚手架生成的 `metadata.yaml`。`schema_version: 2` 和 `runtime.api: sdk` 声明这是 SDK 插件。`main:HelloPlugin` 指向 `main.py` 中的 `HelloPlugin` 类。修改文件名或类名时，记得同步修改入口。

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

这次我们只需要回复指令，保留脚手架生成的 `capabilities: {}` 就可以了。等你需要申请权限或填写其他字段时，可以查阅[插件元数据](./guides/plugin-metadata.md)。

## 注册指令 {#command}

接下来，打开 `main.py`。模板已经帮你注册了 `/hello` 指令。`event` 携带当前消息的信息，`plain_result` 生成文本回复。

<!--@include: ../_shared/plugin-new.md#hello-sdk-->

## 运行和调试 {#run}

在插件目录中先运行静态检查。`check` 会检查元数据、入口、装饰器、权限和依赖声明，不会执行插件代码。通过后用 `run` 启动本地 Runner。

```sh
astr dev plugin check
astr dev plugin run
```

1. 看到 `listening at ws://127.0.0.1:6196` 后保持终端运行。
2. 打开同一台机器上 AstrBot WebUI 的**插件**页，点击右下角的 **+**，选择**远程插件**。
3. 在**正向连接**中填入 `ws://127.0.0.1:6196`，连接并确认申请的权限。

<!--@include: ../_shared/plugin-new.md#check-->

修改代码后，按 `Ctrl+C` 停止 Runner，再运行 `astr dev plugin run`。同一实例中，同一个插件 ID 只保留一份安装，避免同时加载本地插件和远程 Runner。

::: details 端口、认证和托管实例
- 使用 `--port 6200` 更换端口，同时修改 WebUI 中的连接地址。
- 如需连接认证，在运行前设置环境变量 `ASTRBOT_RUNNER_TOKEN`，在 Core 中填写相同的令牌。
- 使用 `astr instance list` 查找实例 ID。传入 `--instance <id>` 后，按提示完成托管实例的插件注册、授权和重启。
:::

## Python 依赖 {#python-dependencies}

将第三方包写入 `pyproject.toml` 的 `project.dependencies` 列表。`run` 在独立的虚拟环境中安装依赖并启动插件。需要生成 ZIP 时，按[发布插件](./plugin-publish.md#package)中的步骤检查并打包。

<!--@include: ../_shared/plugin-new.md#next-->
