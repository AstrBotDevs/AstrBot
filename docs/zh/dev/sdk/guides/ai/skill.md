# Skill

<!--@include: ../../../_shared/ai/skill.md#intro-->

在[术语解释插件](../ai.md)的 `metadata.yaml` 中保留原有的聊天权限，增加 `skill.provide`，允许 AstrBot 读取插件提供的技能文件。

```yaml
capabilities:
  required:
    - id: models.chat
    - id: skill.provide
```

<!--@include: ../../../_shared/ai/skill.md#files-->

若直接提供 `skills/SKILL.md`，SDK 会把整个目录作为一个 Skill，名称取自 `metadata.yaml` 的 `name`，不会再单独发现下面的其他 Skill。

<!--@include: ../../../_shared/ai/skill.md#verify-->

本地插件由 AstrBot 读取技能目录。外部 Runner 获得授权后，在握手时提供技能清单。请只把准备提供给 AstrBot 的文件放入技能目录，避免使用符号链接。
