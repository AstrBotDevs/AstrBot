<!-- #region intro -->
A skill gives an agent a reusable procedure, such as formatting a technical term as a flashcard. To expose a function that calculates or looks up a value, see [tools](./tools.md).

## Bundle a skill {#bundle-skill}
<!-- #endregion intro -->

<!-- #region files -->
Add a skill under the plugin root.

```text
astrbot_plugin_glossary/
  main.py
  metadata.yaml
  skills/
    glossary-card/
      SKILL.md
```

Save the following content to `skills/glossary-card/SKILL.md`. The `description` tells the agent when to use it.

```md
---
name: glossary-card
description: Use when the user asks for a flashcard about a technical term.
---

# Glossary card

1. Use the term and its full name in the title.
2. Explain its purpose in one plain sentence.
3. Give one everyday use case.
```

Give each skill its own subdirectory. The directory name becomes the skill name. See [a minimal SKILL.md example](../../../../use/skills.md#a-minimal-skill-md) for another example.
<!-- #endregion files -->

<!-- #region verify -->
## Verify discovery {#verify-skill}

Reload the plugin and enable `glossary-card` under **Plugins → Skills** in the WebUI. Check that the current persona allows the skill. In a regular chat, ask the agent to use glossary-card to make an API flashcard. The `/glossary` command calls the model directly and does not load skills automatically.

The WebUI lists the source plugin. Edit the skill files in the plugin project. AstrBot updates or removes them with the plugin.
<!-- #endregion verify -->
