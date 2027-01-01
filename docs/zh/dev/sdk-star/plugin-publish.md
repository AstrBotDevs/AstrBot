# 发布插件

<!--@include: ../_shared/plugin-publish.md#prepare-->

确认目标 AstrBot 实例和市场支持 SDK 插件，在 README 中列出实测的 Core 和 SDK 版本，解释每项[所需权限](./guides/plugin-metadata.md#capabilities)的用途。验证未授予可选权限时插件仍能正常启动。

核对 `runtime.entrypoint` 的模块和类名。把 Python 依赖写入 `pyproject.toml`。本地安装时，非空的 `project.dependencies` 优先于 `requirements.txt`，两份列表不会合并。

在插件目录中预览文件列表，再生成 ZIP。`pack` 会先执行静态检查，默认将压缩包写入 `dist/`。

```sh
astr dev plugin pack --dry-run
astr dev plugin pack
```

<!--@include: ../_shared/plugin-publish.md#submit-->
