# Skill

插件可以在根目录下的 `skills/` 文件夹中提供 Skill。AstrBot 会自动发现其中的 Skill，并将所属插件显示为来源。

## 目录结构

提供多个 Skill 时，每个 Skill 使用独立的子目录，目录名用作 Skill 名称。

```text
your_plugin/
  metadata.yaml
  main.py
  skills/
    web-search-helper/
      SKILL.md
    report-writer/
      SKILL.md
```

只提供一个 Skill 时，也可以把 `SKILL.md` 直接放在 `skills/` 下。此时使用插件的目录名作为 Skill 名称。

```text
your_plugin/
  skills/
    SKILL.md
```

编写技能说明时，可以参考 [最小的 SKILL.md 示例](../../../../use/skills.md#一份最小的-skill-md)。

> [!WARNING]
> **Skill 命名与文件格式要求**：
> - Skill 目录名（或单 Skill 时的插件目录名）必须满足正则 `^[\w.-]+$`（不可含空格或斜杠）。
> - `SKILL.md` 必须使用 **无 BOM 的 UTF-8** 编码，且 YAML Frontmatter 的起始分隔线 `---` 必须位于文件**第 1 行**。
> - Frontmatter 中仅读取 `description`（字符串），**`name` 字段会被忽略**——Skill 的最终名称始终由目录名决定。

## 在 WebUI 中管理

在 WebUI 的 `插件 → 技能` 中可以查看插件提供的 Skill，并启用或停用。Skill 文件由所属插件管理，随插件更新或卸载。如需编辑文件，请在插件项目中修改。
