# Skills

<!--@include: ../../../_shared/ai/skill.md#intro-->

Keep the chat capability in the [glossary plugin](../ai.md) manifest and add `skill.provide` to let AstrBot read the bundled files.

```yaml
capabilities:
  required:
    - id: models.chat
    - id: skill.provide
```

<!--@include: ../../../_shared/ai/skill.md#files-->

If you include `skills/SKILL.md` directly, the SDK treats the entire directory as one skill, uses the `name` from `metadata.yaml`, and skips separate discovery of nested skills.

<!--@include: ../../../_shared/ai/skill.md#verify-->

AstrBot reads local plugin skills from disk. An authorized external runner supplies a skill inventory during the handshake. Only include files intended for AstrBot in the skill directory and avoid symbolic links.
