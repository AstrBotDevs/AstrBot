# 开始

<!--@include: ../_shared/plugin-new.md#welcome-->

你正在阅读 **AstrBot Plugin SDK 开发指南**。从 AstrBot 4.31 开始，我们推荐使用 SDK 开发新插件。SDK 插件在独立于 AstrBot Core 的进程中运行。

<!--@include: ../_shared/plugin-new.md#create-->

<!--@include: ../_shared/plugin-new.md#files-->

## 填写插件元数据 {#plugin-metadata}

在插件目录中创建 `metadata.yaml`，将 `zhangsan` 换成你的作者名。AstrBot 通过 `schema_version: 2` 和 `runtime.api: sdk` 识别 SDK 插件。`main:HelloPlugin` 指向 `main.py` 中的 `HelloPlugin` 类。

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

回复当前指令无需额外权限，这里写 `capabilities: {}` 即可。等你需要申请权限或填写其他字段时，可以查阅[插件元数据](./guides/plugin-metadata.md)。

## 注册指令 {#command}

在同一目录创建 `main.py`，用 `@on.command("hello")` 注册 `/hello` 指令。`event` 携带当前消息的快照，`plain_result` 生成文本回复。

<!--@include: ../_shared/plugin-new.md#hello-sdk-->

<!--@include: ../_shared/plugin-new.md#run-->

AstrBot 启动时会扫描 `data/plugins/`，自动为 SDK 插件准备 Python 环境并启动本地 Runner。等到 WebUI 的**插件 → 已安装**中显示 `astrbot_plugin_hello` 已加载，就可以测试指令了。

<!--@include: ../_shared/plugin-new.md#check-->

## Python 依赖 {#python-dependencies}

这个示例只用到了 AstrBot 提供的 SDK。需要第三方包时，在插件根目录创建 `requirements.txt`，每行写一个依赖。AstrBot 会将依赖安装到独立的 Python 环境中。如果插件已有 `pyproject.toml`，且 `project.dependencies` 非空，AstrBot 只使用该列表。发布前请[打包并验证](./plugin-publish.md#package)。

<!--@include: ../_shared/plugin-new.md#next-->
