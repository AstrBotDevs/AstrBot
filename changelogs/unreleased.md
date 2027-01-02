# Unreleased

- Move **Config → AI → Capabilities → Agent Computer Use → Local Permission Policies** to **Config → AI → Common Settings → Agent Computer Use → Workspace and execution permissions**. Existing sandbox profiles need explicit workspace read and write access and a separate execution grant to run code. (#12057)
- **配置文件 → AI → 能力 → 使用电脑能力 → 本地权限策略** 移至 **配置文件 → AI → 通用设置 → 使用电脑能力 → 工作区与执行权限**。已有沙箱配置需先授予对应角色工作区读写权限，再单独授权执行代码。 (#12057)

- WebUI: Removed the **Knowledge Base → Switch to legacy knowledge base** entry and retired the legacy Alkaid pages. Legacy `/alkaid/**` URLs now redirect to the Knowledge Base page (`/alkaid/knowledge-base` → `/knowledge-base`).
- WebUI：移除 **知识库 → 切换到旧版知识库** 入口，并下线旧版 Alkaid 页面。旧版 `/alkaid/**` 链接统一重定向到知识库页面（`/alkaid/knowledge-base` → `/knowledge-base`）。
- WebUI: Show permissions (granted status, required flag, and allowed reload targets) for installed local SDK plugins on the plugin detail **Handlers** tab, and rename the tab label **Plugin Handlers** → **Handlers**.
- WebUI：在插件详情页 **行为** 标签展示本地 SDK 插件的权限信息（授予状态、是否必需、允许的重载目标等），并将标签名称 **插件行为** → **行为**。
