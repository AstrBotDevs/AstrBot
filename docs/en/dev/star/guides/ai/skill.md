# Skill

A plugin can provide Skills in a `skills/` directory at its root. AstrBot discovers the Skills and lists the plugin as their source.

## Directory Structure

For multiple Skills, put each Skill in its own subdirectory. The subdirectory name becomes the Skill name.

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

For a single Skill, you can also put `SKILL.md` directly in `skills/`. AstrBot then uses the plugin directory name as the Skill name.

```text
your_plugin/
  skills/
    SKILL.md
```

See [a minimal SKILL.md example](../../../../use/skills.md#a-minimal-skill-md) for help writing the instructions.

## Manage Skills in the WebUI

Open `Extensions → Skills` to view, enable, or disable Skills provided by plugins. The files are part of the plugin and follow its updates and removal. Edit them in the plugin project.
