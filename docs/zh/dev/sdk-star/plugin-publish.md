# 发布插件

<!--@include: ../_shared/plugin-publish.md#prepare-->

确认目标 AstrBot 实例和市场支持 SDK 插件，在 README 中列出实测的 Core 和 SDK 版本，解释每项[所需权限](./guides/plugin-metadata.md#capabilities)的用途。验证未授予可选权限时插件仍能正常启动。

核对 `runtime.entrypoint` 指向的模块和类名。用到第三方包时，确认插件目录中包含声明 [Python 依赖](./plugin-new.md#python-dependencies)的 `requirements.txt` 或 `pyproject.toml`。

<!--@include: ../_shared/plugin-publish.md#submit-->
