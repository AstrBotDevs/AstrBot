# Skill

Skill 适合把一套可复用的工作步骤交给 Agent。比如，让 Agent 把术语整理成固定格式的学习卡片。要提供能执行计算或查询的函数，参见[工具](./tools.md)。

## 随插件提供 Skill

在[术语解释插件](../ai.md)的 `metadata.yaml` 中保留原有的聊天权限，增加 `skill.provide`，允许 AstrBot 读取插件提供的技能文件。

```yaml
capabilities:
  required:
    - id: models.chat
    - id: skill.provide
```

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

一个插件可以提供多个 Skill，每个 Skill 占用一个子目录。若直接提供 `skills/SKILL.md`，SDK 会把整个目录作为一个 Skill，名称取自 `metadata.yaml` 的 `name`，不会再单独发现下面的其他 Skill。

## 验证加载结果

重载插件，在 WebUI 的「插件 → 技能」中查看 `glossary-card` 并确认已启用。检查当前人格允许使用该技能，然后在普通对话中请求「请使用 glossary-card 制作一张 API 学习卡片」。直接调用 `models.chat()` 的 `/glossary` 指令不会自行加载 Skill。

本地插件由 AstrBot 读取技能目录。外部 Runner 获得授权后，在握手时提供技能清单。请只把准备提供给 AstrBot 的文件放入技能目录，避免使用符号链接。
