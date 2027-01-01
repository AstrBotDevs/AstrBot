<!-- #region intro -->
Skill 适合把一套可复用的工作步骤交给 Agent。比如，让 Agent 把术语整理成固定格式的学习卡片。要提供能执行计算或查询的函数，参见[工具](./tools.md)。

## 随插件提供 Skill {#bundle-skill}
<!-- #endregion intro -->

<!-- #region files -->
在插件根目录下添加技能文件。

```text
astrbot_plugin_glossary/
  main.py
  metadata.yaml
  skills/
    glossary-card/
      SKILL.md
```

将下列内容保存到 `skills/glossary-card/SKILL.md`。用 `description` 写明 Agent 应在什么时候使用它。

```md
---
name: glossary-card
description: 当用户要把技术术语整理成学习卡片时使用。
---

# 术语卡片

1. 在标题中写出术语及其全称。
2. 用一句通俗的话说明用途。
3. 给出一个日常使用场景。
```

一个插件可以提供多个 Skill。为每个 Skill 创建一个子目录，目录名就是 Skill 名。也可以参考[最小的 SKILL.md 示例](../../../../use/skills.md#一份最小的-skill-md)。
<!-- #endregion files -->

<!-- #region verify -->
## 验证加载结果 {#verify-skill}

重载插件，打开 WebUI 的「插件 → 技能」，找到 `glossary-card` 并启用。检查当前人格允许使用该技能，然后在普通对话中请求「请使用 glossary-card 制作一张 API 学习卡片」。`/glossary` 指令直接调用模型，不会自行加载 Skill。

WebUI 会显示提供 Skill 的插件。要修改说明，请编辑插件项目中的文件。更新或卸载插件时，AstrBot 也会更新或移除它提供的 Skill。
<!-- #endregion verify -->
