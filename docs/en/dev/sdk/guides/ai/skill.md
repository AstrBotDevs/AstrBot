# Skills

A skill gives an agent a reusable procedure, such as formatting a technical term as a flashcard. To expose a function that calculates or looks up a value, see [tools](./tools.md).

## Bundle a skill

Keep the chat capability in the [glossary plugin](../ai.md) manifest and add `skill.provide` to let AstrBot read the bundled files.

```yaml
capabilities:
  required:
    - id: models.chat
    - id: skill.provide
```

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

Give each skill its own subdirectory. If you include `skills/SKILL.md` directly, the SDK treats the entire directory as one skill, uses the `name` from `metadata.yaml`, and skips separate discovery of nested skills.

## Verify discovery

Reload the plugin, find `glossary-card` under **Plugins → Skills** in the WebUI, and confirm that it is enabled. Check that the current persona allows it. In a regular chat, ask the agent to use glossary-card to make an API flashcard. The `/glossary` command calls `models.chat()` directly and does not load skills automatically.

AstrBot reads local plugin skills from disk. An authorized external runner supplies a skill inventory during the handshake. Only include files intended for AstrBot in the skill directory and avoid symbolic links.
