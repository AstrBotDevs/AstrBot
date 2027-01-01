# 开始

<!--@include: ../_shared/plugin-new.md#welcome-->

你正在阅读 AstrBot 的**进程内插件（In-Process）开发指南**。进程内插件使用 `astrbot.api`，与 AstrBot Core 共用一个 Python 进程。

AstrBot 4.31 引入了新的插件运行时，支持插件在独立进程中运行并按需申请权限。如果你正在开发新插件，我们推荐使用 [AstrBot Plugin SDK](../sdk-star/plugin-new.md) 接入新运行时，以获得更稳定、更安全的运行环境。

<!--@include: ../_shared/plugin-new.md#create-->

::: details 想从 GitHub 模板开始？
你也可以用模板代替上面的 `mkdir` 步骤。

1. 打开 [helloworld 插件模板](https://github.com/Soulter/helloworld)，点击 **Use this template → Create new repository**。
2. 将仓库命名为 `astrbot_plugin_hello`，点击 **Create repository**。
3. 把刚刚创建的仓库克隆到 AstrBot 项目的 `data/plugins/` 下。

接下来的步骤中，用示例代码替换模板中的同名文件即可。
:::

<!--@include: ../_shared/plugin-new.md#files-->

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

<!--@include: ../_shared/plugin-new.md#run-->

<!--@include: ../_shared/plugin-new.md#check-->

## Python 依赖 {#python-dependencies}

将第三方 Python 包写入插件根目录的 [`requirements.txt`](https://pip.pypa.io/en/stable/reference/requirements-file-format/)，AstrBot 会通过 pip 安装这些依赖。发布前请在干净环境里[验证安装和打包结果](./plugin-publish.md#package)。

<!--@include: ../_shared/plugin-new.md#next-->
