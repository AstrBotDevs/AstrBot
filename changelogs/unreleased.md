# Unreleased

- QQ Official: `At(qq="all")` now sends an `@everyone` mention instead of being silently discarded.

### ChatUI subagents / ChatUI 子代理

- ChatUI 左下角「设置」新增「子代理」页：开关子代理、勾选专用 Agent，或点击「配置专用 Agent」新建、编辑、删除。修改保存在当前对话所用的配置文件中，与「配置文件 → AI → 能力 → 子代理」是同一份设置。新入口：ChatUI `设置 → 子代理`；原入口保留。
- ChatUI's **Settings** (bottom left) adds a **Subagents** page: turn subagents on or off, select specialized agents, or select **Configure Specialized Agents** to create, edit and delete them. Changes are saved to the profile the current conversation uses, the same settings as **Config → AI → Capabilities → Subagents**. New entry: ChatUI `Settings → Subagents`; the existing entry stays.
- 输入框「＋」菜单里的配置文件改为在页面加载时按当前对话解析，不再等到第一次打开这个菜单，所以刷新后「设置 → 子代理」和新建对话都以当前对话的配置文件为准。配置页的测试聊天不变，它的「设置」里也没有「子代理」页。
- The config profile in the input's **+** menu is now resolved for the open conversation when the page loads instead of when the menu is first opened, so after a reload **Settings → Subagents** and new conversations follow the current conversation's profile. The config page's test chat is unchanged and its **Settings** has no **Subagents** page.
