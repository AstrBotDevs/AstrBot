# 发布 SDK 插件

SDK 仍处在技术预览阶段。发布前，先确认目标版本的 AstrBot 支持 SDK Bridge，并在 README 开头列出实际测试过的 Core 和 SDK 版本。这样用户在安装前就能判断是否兼容。

## 用干净环境验证

1. 将仓库根目录作为插件目录，检查 [`metadata.yaml`](./plugin-new.md#plugin-metadata) 和入口文件是否都被 Git 跟踪。确认 `runtime.api` 为 `sdk`，并核对 `runtime.entrypoint` 中的模块和类名。
2. 在插件的 `pyproject.toml` 中列出 Python 依赖。若同时提供 `requirements.txt`，非空的 `project.dependencies` 优先，两份依赖不会合并。
3. 只安装这一份插件，按 README 操作。验证首次加载、指令回复、重载，以及用户未授予可选权限时的行为。
4. 检查压缩包中是否包含必要的静态资源、视图与配置模板。移除虚拟环境、缓存、密钥、日志和本地用户数据。

## 发布与分发

将源码推送到 GitHub。在 README 中列出安装步骤、可以直接测试的指令、依赖的平台以及每项[所需权限](https://astrbotdevs.github.io/astrbot-plugin-sdk/capabilities-v1/)的用途。

如要提交市场，先核对[插件市场规范](../plugin-market/2026-11-25.md)及 [AstrBot Cloud 提交页](https://cloud.astrbot.app/publish)对目标运行方式的支持情况。提交需要 AstrBot Cloud 账号，插件压缩包不得超过 16 MB。
