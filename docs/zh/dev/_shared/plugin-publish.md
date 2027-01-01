<!-- #region prepare -->
感谢您为 AstrBot 生态做出贡献！如果你想把写好的插件分享给更多人，可以将它发布到 AstrBot 插件市场。

先为第一次使用你插件的人写一份 README。介绍插件的用途、支持的平台、测试过的版本和安装步骤。别忘了给出一条可以直接试用的指令和预期回复。

## 发布前检查 {#prepare}

- 将插件根目录作为 Git 仓库根目录。确认 Git 已跟踪 [`metadata.yaml`](./guides/plugin-metadata.md)、入口文件、配置模板、翻译和视图等必要资源。
- 检查插件版本和兼容范围。更新已发布的插件时，保持 `author` 和 `name` 不变。
- 把运行数据放到[插件存储](./guides/storage.md)，避免更新或重装时丢失。测试正常流程和失败情况，处理网络超时等错误。
- 提交前为关键逻辑补充注释并用 [Ruff](https://docs.astral.sh/ruff/) 格式化代码。在异步处理器里用 `aiohttp` 或 `httpx` 的异步客户端发送请求，避免用 `requests` 阻塞事件循环。
- 扩展已有插件时，建议先向原项目提交 PR。借鉴其他项目时，在 README 中注明来源并遵守原许可证。

## 打包并验证 {#package}
<!-- #endregion prepare -->

<!-- #region submit -->
将准备发布的插件目录打包成 ZIP。排除 `.git`、`.venv`、`__pycache__`、`node_modules` 和本地开发配置。

检查压缩包。解压后，插件根目录应包含 `metadata.yaml` 和入口文件。按 README 在干净的测试实例上安装，验证首次加载、指令回复、配置保存和重载。

## 提交插件市场 {#submit}

1. 将源码推送到 GitHub，检查仓库地址、分类和版本是否符合[插件市场规范](../plugin-market/2026-11-25.md)。
2. 注册或登录 AstrBot Cloud，打开[插件发布页面](https://cloud.astrbot.app/publish)提交插件。

::: warning 大小限制
插件 ZIP 包不得超过 **16 MB**。超过限制时，发布流水线会拒绝提交。
:::

压缩图片和音频，精简依赖。用 `.gitignore` 排除虚拟环境、缓存、日志、密钥和用户数据。还可以用 `.gitattributes` 或独立发布分支控制归档内容。确有必要超过大小限制时，请联系维护者。

如果你在发布时遇到问题，欢迎加入我们的开发者 QQ 群 `1039761811` 交流。
<!-- #endregion submit -->
