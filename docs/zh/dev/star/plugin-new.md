# 开始

<!--@include: ../_shared/plugin-new.md#welcome-->

你正在阅读 AstrBot 的**进程内插件（In-Process）开发指南**。进程内插件使用 `astrbot.api`，与 AstrBot Core 共用一个 Python 进程。

AstrBot 4.31 引入了新的插件运行时，支持插件在独立进程中运行并按需申请权限。如果你正在开发新插件，我们推荐使用 [AstrBot Plugin SDK](../sdk-star/plugin-new.md) 接入新运行时，以获得更稳定、更安全的运行环境。

## 创建插件 {#create}

接下来，我们会在本地 AstrBot 项目的 `data/plugins/` 目录中创建和调试插件。

请先安装 Git、Python 3.12 或更高版本和 uv。我们先把 AstrBot 克隆到本地，再为插件创建一个目录。如果你已经有了 AstrBot 的源码，在项目根目录下执行最后一条命令就可以了。

```sh
git clone https://github.com/AstrBotDevs/AstrBot
cd AstrBot
mkdir -p data/plugins/astrbot_plugin_hello
```

::: details 想从 GitHub 模板开始？
你也可以用模板代替上面的 `mkdir` 步骤。

1. 打开 [helloworld 插件模板](https://github.com/Soulter/helloworld)，点击 **Use this template → Create new repository**。
2. 将仓库命名为 `astrbot_plugin_hello`，点击 **Create repository**。
3. 把刚刚创建的仓库克隆到 AstrBot 项目的 `data/plugins/` 下。

接下来的步骤中，用示例代码替换模板中的同名文件即可。
:::

用你喜欢的编辑器打开 AstrBot 项目，找到 `data/plugins/astrbot_plugin_hello/`。我们先在这里准备两个文件。

```text
AstrBot/data/plugins/astrbot_plugin_hello/
├── main.py
└── metadata.yaml
```

## 填写插件元数据 {#plugin-metadata}

在插件根目录创建 `metadata.yaml`。将 `zhangsan` 换成你的作者名，保持 `name` 与插件目录名一致。

```yaml
name: astrbot_plugin_hello
desc: "An AstrBot plugin for hello"
author: "zhangsan"
version: "0.1.0"
```

第一次开发插件，填好这四个字段就可以了。等你需要声明支持的平台、市场分类或插件依赖时，可以查阅[插件元数据](./guides/plugin-metadata.md)。

## 注册指令 {#command}

接下来，在同一目录创建 `main.py`。我们用 `@filter.command("hello")` 注册 `/hello`。`event` 携带当前消息的信息，`plain_result` 生成文本回复。

<!--@include: ../_shared/plugin-new.md#hello-star-->

## 运行和调试 {#run}

回到 AstrBot 项目根目录，按[源码部署指南](../../deploy/astrbot/cli.md)启动 AstrBot。首次运行可使用以下命令。

```sh
uv sync
uv run main.py
```

<!--@include: ../_shared/plugin-new.md#check-->

修改代码后，在 WebUI 的**插件**页找到插件卡片，点击刷新图标重载。如果加载失败，在**已安装**中查看标记为**加载失败**的插件，修复错误后再次重载。

## Python 依赖 {#python-dependencies}

将第三方 Python 包写入插件根目录的 [`requirements.txt`](https://pip.pypa.io/en/stable/reference/requirements-file-format/)，AstrBot 会通过 pip 安装这些依赖。发布前请在干净环境里[验证安装和打包结果](./plugin-publish.md#package)。

<!--@include: ../_shared/plugin-new.md#next-->
