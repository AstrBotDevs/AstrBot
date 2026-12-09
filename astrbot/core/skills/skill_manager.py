from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import uuid
import zipfile
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING
from urllib.parse import quote

import yaml

from astrbot.core import logger, sp
from astrbot.core.resource_settings import (
    LEGACY_SKILLS_KEY,
    SETTINGS_SCOPE,
    ResourceRef,
)
from astrbot.core.skills.skill_uri import (
    SkillCatalog,
    SkillCatalogEntry,
    build_skill_root_uri,
    build_skill_uri,
    normalize_plugin_uri_id,
    remote_skill_resolvers,
    skill_info_to_catalog_entry,
    workspace_registry,
)
from astrbot.core.utils.astrbot_path import (
    get_astrbot_builtin_plugin_path,
    get_astrbot_data_path,
    get_astrbot_plugin_path,
    get_astrbot_skills_path,
    get_astrbot_temp_path,
)

if TYPE_CHECKING:
    from astrbot.core.astr_agent_runtime.computer.sandbox_registry import (
        SandboxInstance,
    )

SKILLS_CONFIG_FILENAME = "skills.json"
SANDBOX_SKILLS_CACHE_FILENAME = "sandbox_skills_cache.json"
SANDBOX_SKILLS_ROOT = "skills"
SANDBOX_PLUGIN_SKILLS_DIR = ".astrbot-plugin-skills"
SANDBOX_WORKSPACE_ROOT = "/workspace"
WORKSPACE_SKILLS_ROOT = "skills"
WORKSPACE_SKILL_FRONTMATTER_MAX_CHARS = 64 * 1024
_SANDBOX_SKILLS_CACHE_VERSION = 2

_SKILL_NAME_RE = re.compile(r"^[\w.-]+$")


def _normalize_skill_name(name: str | None) -> str:
    raw = str(name or "")
    return re.sub(r"\s+", "_", raw.strip())


def _is_valid_skill_name(name: object) -> bool:
    """Return whether a skill name is a safe single-segment directory name.

    Args:
        name: Candidate skill name supplied by a caller.

    Returns:
        True if the name cannot traverse outside the skills root.
    """
    return (
        isinstance(name, str)
        and bool(name.strip())
        and name.rstrip(" .") not in {"", ".", ".."}
        and not any(ch in name for ch in ("/", "\\", "\x00"))
        and Path(name).parts == (name,)
    )


def sandbox_skill_directory(name: str, plugin_id: str | None = None) -> PurePosixPath:
    """Return the skill directory relative to the sandbox skills root.

    Args:
        name: The skill name.
        plugin_id: The owning plugin ID for a plugin skill.

    Returns:
        The directory used by sandbox sync and the skill inventory.
    """
    if plugin_id is not None:
        plugin_dir = hashlib.sha256(plugin_id.encode()).hexdigest()
        return PurePosixPath(SANDBOX_PLUGIN_SKILLS_DIR, plugin_dir, name)
    return PurePosixPath(name)


def _default_sandbox_skill_path(directory: str | PurePosixPath) -> str:
    return str(
        PurePosixPath(SANDBOX_WORKSPACE_ROOT, SANDBOX_SKILLS_ROOT)
        / directory
        / "SKILL.md"
    )


def _normalize_cached_sandbox_skill_path(
    name: str, path: str, plugin_dir: str = ""
) -> str:
    directory = (
        PurePosixPath(SANDBOX_PLUGIN_SKILLS_DIR, plugin_dir, name)
        if plugin_dir
        else PurePosixPath(name)
    )
    pure_path = PurePosixPath(path.strip().replace("\\", "/"))
    expected = (directory / "SKILL.md").parts
    if ".." in pure_path.parts or pure_path.parts[-len(expected) :] != expected:
        return _default_sandbox_skill_path(directory)
    return str(pure_path)


def _is_ignored_zip_entry(name: str) -> bool:
    parts = PurePosixPath(name).parts
    if not parts:
        return True
    return parts[0] == "__MACOSX"


def _normalize_skill_markdown_path(
    skill_dir: Path,
    *,
    rename_legacy: bool = True,
) -> Path | None:
    """Return the canonical `SKILL.md` path for a skill directory.

    If only legacy `skill.md` exists, it is renamed to `SKILL.md` in-place.
    """
    canonical = skill_dir / "SKILL.md"
    entries = set()
    if skill_dir.exists():
        entries = {entry.name for entry in skill_dir.iterdir()}
    if "SKILL.md" in entries:
        return canonical
    legacy = skill_dir / "skill.md"
    if "skill.md" not in entries:
        return None
    try:
        if not rename_legacy:
            return legacy
        tmp = skill_dir / f".{uuid.uuid4().hex}.tmp_skill_md"
        legacy.rename(tmp)
        tmp.rename(canonical)
    except OSError:
        return legacy
    return canonical


@dataclass
class SkillInfo:
    name: str
    description: str
    path: str
    active: bool
    source_type: str = "local_only"
    source_label: str = "local"
    local_exists: bool = True
    sandbox_exists: bool = False
    plugin_name: str = ""
    readonly: bool = False
    preset: bool = False
    plugin_id: str | None = None
    uri: str = ""
    entry_uri: str = ""
    source_id: str | None = None
    lifetime: str = "persistent"

    @property
    def resource_ref(self) -> ResourceRef:
        if self.source_type == "plugin":
            return ResourceRef(
                "skill", "plugin", self.plugin_id or self.plugin_name, self.name
            )
        if self.source_type in {"sandbox_only", "sandbox", "workspace", "remote"}:
            source = (
                "sandbox"
                if self.source_type in {"sandbox_only", "sandbox"}
                else self.source_type
            )
            return ResourceRef("skill", source, self.source_id, self.name)
        return ResourceRef("skill", "local", None, self.name)


def _parse_frontmatter_description(text: str) -> str:
    """Extract the ``description`` value from YAML frontmatter.

    Expects the standard SKILL.md format used by OpenAI Codex CLI and
    Anthropic Claude Skills::

        ---
        name: my-skill
        description: What this skill does and when to use it.
        ---
    """
    if not text.startswith("---"):
        return ""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return ""
    end_idx = None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end_idx = i
            break
    if end_idx is None:
        return ""

    frontmatter = "\n".join(lines[1:end_idx])
    try:
        payload = yaml.safe_load(frontmatter) or {}
    except yaml.YAMLError:
        return ""
    if not isinstance(payload, dict):
        return ""

    description = payload.get("description", "")
    if not isinstance(description, str):
        return ""
    return description.strip()


_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1F\x7F]")


def _sanitize_prompt_description(description: str) -> str:
    description = description.replace("`", "")
    description = _CONTROL_CHARS_RE.sub(" ", description)
    description = " ".join(description.split())
    return description


def _sanitize_skill_display_name(name: str) -> str:
    if _SKILL_NAME_RE.fullmatch(name):
        return name
    return "<invalid_skill_name>"


def _resolve_prompt_entry_uri(skill: SkillInfo | SkillCatalogEntry) -> str:
    if skill.entry_uri:
        candidate = skill.entry_uri
    else:
        safe_name = (
            skill.name
            if _SKILL_NAME_RE.fullmatch(skill.name) and skill.name not in {".", ".."}
            else "invalid-skill"
        )
        if skill.source_type == "plugin":
            raw_id = (
                skill.source_id
                or skill.plugin_id
                or skill.plugin_name
                or skill.source_label
                or "plugin"
            )
            candidate = build_skill_uri(
                "plugin",
                safe_name,
                "SKILL.md",
                source_id=normalize_plugin_uri_id(raw_id),
            )
        elif skill.source_type == "workspace":
            candidate = build_skill_uri(
                "workspace",
                safe_name,
                "SKILL.md",
                source_id=skill.source_id or "ws-session",
            )
        elif skill.source_type in {"sandbox_only", "sandbox"}:
            candidate = build_skill_uri(
                "sandbox",
                safe_name,
                "SKILL.md",
                source_id=skill.source_id or "sbx-default",
            )
        elif skill.source_type == "remote":
            candidate = build_skill_uri(
                "remote",
                safe_name,
                "SKILL.md",
                source_id=skill.source_id or "remote",
            )
        else:
            candidate = build_skill_uri("data", safe_name, "SKILL.md")
    sanitized = _CONTROL_CHARS_RE.sub("", candidate.replace("`", ""))
    return sanitized


def build_skills_prompt(skills: Sequence[SkillInfo | SkillCatalogEntry]) -> str:
    """Build the skills section of the system prompt using ``astrbot://skill/...`` URIs.

    Args:
        skills: Available skills or catalog entries, which may share a name across sources.

    Returns:
        The skill inventory with canonical entry URIs and on-demand read/upload rules.
    """
    skills_lines: list[str] = []
    example_uri = ""
    name_counts = Counter(skill.name for skill in skills)
    for skill in skills:
        display_name = _sanitize_skill_display_name(skill.name)
        if name_counts[skill.name] > 1:
            ref = skill.resource_ref
            if ref is not None:
                source = quote(ref.source_id or ref.source, safe="/")
            else:
                source = quote(skill.source_id or skill.source_type, safe="/")
            display_name += f" ({source})"

        description = skill.description or "No description"
        if skill.source_type in {"sandbox_only", "sandbox", "workspace", "remote"}:
            description = _sanitize_prompt_description(description)
            if not description:
                description = "Read SKILL.md for details."

        rendered_uri = _resolve_prompt_entry_uri(skill)
        skills_lines.append(
            f"- **{display_name}**: {description}\n  URI: `{rendered_uri}`"
        )
        if not example_uri:
            example_uri = rendered_uri
    skills_block = "\n".join(skills_lines)
    example_uri = example_uri or "astrbot://skill/data/<skill-id>/SKILL.md"

    return (
        "## Skills\n\n"
        "You have specialized skills — reusable instruction bundles addressed "
        "by `astrbot://skill/...` virtual resource URIs. Each skill has a **name**, "
        "a **description**, and an entry `SKILL.md` URI.\n\n"
        "### Available skills\n\n"
        f"{skills_block}\n\n"
        "### Skill rules\n\n"
        "1. **Discovery** — The list above is the complete skill inventory "
        "for this session. Full instructions are in the referenced "
        "`SKILL.md` URI.\n"
        "2. **When to trigger** — Use a skill if the user names it "
        "explicitly, or if the task clearly matches the skill's description. "
        "*Never silently skip a matching skill* — either use it or briefly "
        "explain why you chose not to.\n"
        "3. **Mandatory grounding** — Before executing any skill you MUST "
        "first read its `SKILL.md` in full using `astrbot_file_read_tool` with "
        f'the exact `astrbot://skill/...` URI shown above (e.g. `astrbot_file_read_tool(path="{example_uri}")`). '
        "Reading a skill URI never copies or uploads files. "
        "Never rely on memory or assumptions about a skill's content.\n"
        "4. **Progressive disclosure** — Load only what is directly "
        "referenced from `SKILL.md`:\n"
        "   - Read referenced files using `astrbot_file_read_tool` with their "
        "`astrbot://skill/.../<relative-path>` URI.\n"
        "   - If a script or asset must execute inside a sandbox, explicitly "
        'upload only that single file with `astrbot_upload_file(local_path="astrbot://skill/...")` '
        "(optionally passing `sandbox_id` to target a specific sandbox) and run "
        "the returned sandbox path.\n"
        "   - Do NOT bulk-load or recursively copy every file in the skill directory.\n"
        "5. **Coordination** — When multiple skills apply, pick the minimal "
        "set needed. Announce which skill(s) you are using and why "
        "(one short line). Prefer `astrbot_*` tools when running skill "
        "scripts.\n"
        "6. **Context hygiene** — Avoid deep reference chasing; open only "
        "files that are directly linked from `SKILL.md`.\n"
        "7. **Failure handling** — If a skill cannot be applied, state the "
        "issue clearly and continue with the best alternative.\n"
    )


class SkillManager:
    def __init__(
        self,
        skills_root: str | None = None,
        plugins_root: str | None = None,
    ) -> None:
        self.skills_root = skills_root or get_astrbot_skills_path()
        self.plugins_root = plugins_root or get_astrbot_plugin_path()
        data_path = Path(get_astrbot_data_path())
        self.config_path = str(data_path / SKILLS_CONFIG_FILENAME)
        self.sandbox_skills_cache_path = str(data_path / SANDBOX_SKILLS_CACHE_FILENAME)
        os.makedirs(self.skills_root, exist_ok=True)

    def _iter_plugin_skill_dirs(self) -> list[tuple[str, str, Path, bool]]:
        """Return plugin-provided skill directories and preset status."""
        plugin_dirs: list[tuple[Path, bool]] = []
        plugins_root = Path(self.plugins_root)
        try:
            if plugins_root.is_dir():
                for plugin_dir in plugins_root.iterdir():
                    try:
                        if plugin_dir.is_dir():
                            plugin_dirs.append((plugin_dir, False))
                    except OSError as exc:
                        logger.warning(
                            f"Skip unreadable plugin directory {plugin_dir}: {exc}"
                        )
        except OSError as exc:
            logger.warning(f"Cannot list plugin directory {plugins_root}: {exc}")

        from astrbot.core.star.star import star_registry

        builtin_plugins_root = Path(get_astrbot_builtin_plugin_path())
        builtin_plugin_names = {
            metadata.root_dir_name
            for metadata in star_registry
            if metadata.reserved and metadata.root_dir_name
        }
        for plugin_name in builtin_plugin_names:
            plugin_dir = builtin_plugins_root / plugin_name
            try:
                if plugin_dir.is_dir():
                    plugin_dirs.append((plugin_dir, True))
            except OSError as exc:
                logger.warning(f"Skip unreadable plugin directory {plugin_dir}: {exc}")

        result: list[tuple[str, str, Path, bool]] = []
        for plugin_dir, preset in sorted(
            plugin_dirs,
            key=lambda item: (not item[1], item[0].name),
        ):
            plugin_name = plugin_dir.name
            skills_dir = plugin_dir / "skills"
            try:
                if not skills_dir.is_dir():
                    continue
                direct_skill_md = _normalize_skill_markdown_path(
                    skills_dir,
                    rename_legacy=False,
                )
                if direct_skill_md is not None and _SKILL_NAME_RE.match(plugin_name):
                    result.append((plugin_name, plugin_name, skills_dir, preset))

                for skill_dir in sorted(
                    skills_dir.iterdir(), key=lambda item: item.name
                ):
                    try:
                        if not skill_dir.is_dir():
                            continue
                        skill_name = skill_dir.name
                        if not _SKILL_NAME_RE.match(skill_name):
                            continue
                        if (
                            _normalize_skill_markdown_path(
                                skill_dir, rename_legacy=False
                            )
                            is None
                        ):
                            continue
                        result.append((skill_name, plugin_name, skill_dir, preset))
                    except OSError as exc:
                        logger.warning(
                            f"Skip unreadable plugin skill directory {skill_dir}: {exc}"
                        )
            except OSError as exc:
                logger.warning(
                    f"Skip unreadable plugin skills directory {skills_dir}: {exc}"
                )
        return result

    def _get_plugin_skill_dir(self, name: str) -> Path | None:
        for (
            skill_name,
            _plugin_name,
            skill_dir,
            _preset,
        ) in self._iter_plugin_skill_dirs():
            if skill_name == name:
                return skill_dir
        return None

    def list_workspace_skills(
        self,
        workspace_root: str | Path | None,
        *,
        workspace_id: str | None = None,
    ) -> list[SkillInfo]:
        """List request-scoped skills from a session workspace.

        Args:
            workspace_root: The current session workspace directory.
            workspace_id: Optional opaque workspace ID; auto-assigned when omitted.

        Returns:
            Skills discovered under ``<workspace_root>/skills`` with opaque
            ``astrbot://skill/workspace/<workspace-id>/...`` URIs.
        """
        if not workspace_root:
            return []

        raw_workspace_root = Path(workspace_root)
        skills_root = raw_workspace_root / WORKSPACE_SKILLS_ROOT
        if not skills_root.is_dir():
            return []

        try:
            resolved_workspace_root = raw_workspace_root.resolve(strict=True)
            resolved_skills_root = skills_root.resolve(strict=True)
            if not resolved_skills_root.is_relative_to(resolved_workspace_root):
                return []
            skill_dirs = sorted(
                resolved_skills_root.iterdir(), key=lambda item: item.name
            )
        except OSError:
            return []

        resolved_workspace_id = workspace_id or workspace_registry.get_or_register(
            resolved_workspace_root
        )
        skills: list[SkillInfo] = []
        for skill_dir in skill_dirs:
            if not skill_dir.is_dir():
                continue
            skill_name = skill_dir.name
            if not _SKILL_NAME_RE.match(skill_name):
                continue
            try:
                entry_names = {entry.name for entry in skill_dir.iterdir()}
            except OSError:
                continue
            if "SKILL.md" not in entry_names:
                continue
            skill_md = skill_dir / "SKILL.md"
            if not skill_md.is_file():
                continue

            try:
                resolved_skill_md = skill_md.resolve(strict=True)
            except OSError:
                continue
            if not resolved_skill_md.is_relative_to(resolved_skills_root):
                continue

            description = ""
            try:
                with resolved_skill_md.open(encoding="utf-8") as f:
                    content = f.read(WORKSPACE_SKILL_FRONTMATTER_MAX_CHARS)
                description = _parse_frontmatter_description(content)
            except (OSError, UnicodeError):
                description = ""

            root_uri = build_skill_root_uri(
                "workspace", skill_name, source_id=resolved_workspace_id
            )
            entry_uri = build_skill_uri(
                "workspace", skill_name, "SKILL.md", source_id=resolved_workspace_id
            )
            skills.append(
                SkillInfo(
                    name=skill_name,
                    description=description,
                    path=resolved_skill_md.as_posix(),
                    active=True,
                    source_type="workspace",
                    source_label="workspace",
                    local_exists=True,
                    readonly=True,
                    uri=root_uri,
                    entry_uri=entry_uri,
                    source_id=resolved_workspace_id,
                    lifetime="session",
                )
            )

        return skills

    def _legacy_switches(self) -> dict:
        """Read imported switches, with file fallback before core initialization."""
        legacy = sp.get(
            LEGACY_SKILLS_KEY, None, scope=SETTINGS_SCOPE, scope_id="legacy"
        )
        if legacy is not None:
            return legacy
        path = Path(self.config_path)
        if not path.is_file():
            return {}
        with path.open(encoding="utf-8") as file:
            return json.load(file).get("skills", {})

    def _load_sandbox_skills_cache(self) -> dict:
        if not os.path.exists(self.sandbox_skills_cache_path):
            return {"version": _SANDBOX_SKILLS_CACHE_VERSION, "skills": []}
        try:
            with open(self.sandbox_skills_cache_path, encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                return {"version": _SANDBOX_SKILLS_CACHE_VERSION, "skills": []}
            skills = data.get("skills", [])
            if not isinstance(skills, list):
                skills = []
            return {
                "version": int(data.get("version", 1)),
                "skills": skills,
                "updated_at": data.get("updated_at"),
            }
        except Exception:
            return {"version": _SANDBOX_SKILLS_CACHE_VERSION, "skills": []}

    def _save_sandbox_skills_cache(self, cache: dict) -> None:
        cache.setdefault("version", _SANDBOX_SKILLS_CACHE_VERSION)
        cache["updated_at"] = datetime.now(UTC).isoformat()
        with open(self.sandbox_skills_cache_path, "w", encoding="utf-8") as f:
            json.dump(cache, f, ensure_ascii=False, indent=2)

    def set_sandbox_skills_cache(self, skills: list[dict]) -> None:
        """Persist sandbox skill metadata discovered from runtime side."""
        deduped: dict[tuple[str, str], dict[str, str]] = {}
        for item in skills:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name", "")).strip()
            if not _is_valid_skill_name(name) or not _SKILL_NAME_RE.fullmatch(name):
                continue
            plugin_dir = item.get("plugin_dir", "")
            if not isinstance(plugin_dir, str) or (
                plugin_dir and not re.fullmatch(r"[0-9a-f]{64}", plugin_dir)
            ):
                continue
            description = str(item.get("description", "") or "")
            path = _normalize_cached_sandbox_skill_path(
                name, str(item.get("path", "") or ""), plugin_dir
            )
            deduped[(name, plugin_dir)] = {
                "name": name,
                "description": description,
                "path": path,
                **({"plugin_dir": plugin_dir} if plugin_dir else {}),
            }
        cache = {
            "version": _SANDBOX_SKILLS_CACHE_VERSION,
            "skills": [deduped[key] for key in sorted(deduped)],
        }
        self._save_sandbox_skills_cache(cache)

    def get_sandbox_skills_cache_status(self) -> dict[str, object]:
        """Return live per-instance sandbox preset discovery status."""
        from astrbot.core.astr_agent_runtime.computer.sandbox_registry import (
            sandbox_registry,
        )

        active_instances = sandbox_registry.list_all_active()
        preset_count = sum(len(inst.preset_skills) for inst in active_instances)
        return {
            "exists": bool(active_instances),
            "ready": bool(active_instances),
            "count": preset_count,
            "active_sandboxes": len(active_instances),
            "updated_at": None,
        }

    def list_skills(
        self,
        *,
        active_only: bool = False,
        runtime: str = "local",
        show_sandbox_path: bool = True,
        include_same_names: bool = False,
        session_id: str | None = None,
        sandbox_instances: Sequence[SandboxInstance] | None = None,
    ) -> list[SkillInfo]:
        """List skills with authoritative source attribution and canonical URIs.

        Global ``sandbox_skills_cache.json`` is never consulted for source
        resolution; sandbox presets come exclusively from active per-instance
        sandbox catalogs.
        """
        from astrbot.core.astr_agent_runtime.computer.sandbox_registry import (
            sandbox_registry,
        )
        from astrbot.core.star.star import star_registry

        _ = show_sandbox_path
        skill_configs = self._legacy_switches()
        scoped = {
            row.key: row.value["val"] for row in sp.range_get(SETTINGS_SCOPE, "global")
        }
        plugins = {
            entry.root_dir_name: entry.plugin_id
            for entry in star_registry
            if entry.root_dir_name
        }
        skills_by_key: dict[str, SkillInfo] = {}

        try:
            local_skill_dirs = sorted(Path(self.skills_root).iterdir())
        except OSError as exc:
            # An unreadable skills root must not kill the whole agent request;
            # mirror list_workspace_skills and continue with the other sources.
            logger.warning(
                f"Skill root {self.skills_root} is not readable, skipping local skills: {exc}"
            )
            local_skill_dirs = []

        for entry in local_skill_dirs:
            try:
                if not entry.is_dir():
                    continue
                skill_name = entry.name
                skill_md = _normalize_skill_markdown_path(entry)
                if skill_md is None:
                    continue
            except OSError as exc:
                logger.warning(f"Skip unreadable skill directory {entry}: {exc}")
                continue
            ref = ResourceRef("skill", "local", None, skill_name)
            active = scoped.get(ref.key, {}).get(
                "enabled", skill_configs.get(skill_name, {}).get("active", True)
            )
            if active_only and not active:
                continue
            description = ""
            try:
                content = skill_md.read_text(encoding="utf-8")
                description = _parse_frontmatter_description(content)
            except Exception:
                description = ""
            path_str = str(skill_md).replace("\\", "/")
            root_uri = (
                build_skill_root_uri("data", skill_name)
                if _SKILL_NAME_RE.fullmatch(skill_name)
                else ""
            )
            entry_uri = (
                build_skill_uri("data", skill_name, "SKILL.md") if root_uri else ""
            )
            dedupe_key = (root_uri or ref.key) if include_same_names else skill_name
            skills_by_key[dedupe_key] = SkillInfo(
                name=skill_name,
                description=description,
                path=path_str,
                active=active,
                source_type="local_only",
                source_label="local",
                local_exists=True,
                sandbox_exists=False,
                uri=root_uri,
                entry_uri=entry_uri,
                source_id=None,
                lifetime="persistent",
            )

        for (
            skill_name,
            plugin_name,
            skill_dir,
            preset,
        ) in self._iter_plugin_skill_dirs():
            resolved_plugin_id = plugins.get(plugin_name)
            stable_plugin_id = resolved_plugin_id or plugin_name
            plugin_uri_id = normalize_plugin_uri_id(stable_plugin_id)
            root_uri = build_skill_root_uri(
                "plugin", skill_name, source_id=plugin_uri_id
            )
            entry_uri = build_skill_uri(
                "plugin", skill_name, "SKILL.md", source_id=plugin_uri_id
            )
            ref = ResourceRef("skill", "plugin", stable_plugin_id, skill_name)
            dedupe_key = root_uri if include_same_names else skill_name
            if dedupe_key in skills_by_key:
                continue
            try:
                skill_md = _normalize_skill_markdown_path(
                    skill_dir, rename_legacy=False
                )
            except OSError as exc:
                logger.warning(
                    f"Skip unreadable plugin skill directory {skill_dir}: {exc}"
                )
                continue
            if skill_md is None:
                continue
            active = scoped.get(ref.key, {}).get(
                "enabled", skill_configs.get(skill_name, {}).get("active", True)
            )
            if active_only and not active:
                continue
            description = ""
            try:
                content = skill_md.read_text(encoding="utf-8")
                description = _parse_frontmatter_description(content)
            except Exception:
                description = ""
            skills_by_key[dedupe_key] = SkillInfo(
                name=skill_name,
                description=description,
                path=str(skill_md).replace("\\", "/"),
                active=active,
                source_type="plugin",
                source_label=plugin_name,
                local_exists=True,
                sandbox_exists=False,
                plugin_name=plugin_name,
                plugin_id=resolved_plugin_id,
                readonly=True,
                preset=preset,
                uri=root_uri,
                entry_uri=entry_uri,
                source_id=plugin_uri_id,
                lifetime="persistent",
            )

        if runtime == "sandbox":
            if sandbox_instances is not None:
                instances = [inst for inst in sandbox_instances if inst.active]
            elif session_id is not None:
                instances = sandbox_registry.list_for_session(session_id)
            else:
                instances = sandbox_registry.list_all_active()

            for instance in instances:
                for preset_skill in instance.preset_skills:
                    if not _is_valid_skill_name(
                        preset_skill.name
                    ) or not _SKILL_NAME_RE.fullmatch(preset_skill.name):
                        continue
                    root_uri = build_skill_root_uri(
                        "sandbox",
                        preset_skill.name,
                        source_id=instance.sandbox_id,
                    )
                    entry_uri = build_skill_uri(
                        "sandbox",
                        preset_skill.name,
                        "SKILL.md",
                        source_id=instance.sandbox_id,
                    )
                    dedupe_key = root_uri if include_same_names else preset_skill.name
                    if dedupe_key in skills_by_key:
                        continue
                    skills_by_key[dedupe_key] = SkillInfo(
                        name=preset_skill.name,
                        description=preset_skill.description,
                        path=preset_skill.sandbox_path.replace("\\", "/"),
                        active=True,
                        source_type="sandbox_only",
                        source_label=f"sandbox:{instance.sandbox_id}",
                        local_exists=False,
                        sandbox_exists=True,
                        readonly=True,
                        uri=root_uri,
                        entry_uri=entry_uri,
                        source_id=instance.sandbox_id,
                        lifetime="sandbox",
                    )

        return sorted(skills_by_key.values(), key=lambda skill: (skill.name, skill.uri))

    async def build_catalog_async(
        self,
        *,
        skills: Sequence[SkillInfo],
        workspace_root: str | Path | None = None,
        workspace_id: str | None = None,
        include_remote: bool = True,
    ) -> SkillCatalog:
        """Build an immutable ``SkillCatalog`` binding every URI to its source resolver."""
        entries: list[SkillCatalogEntry] = [
            skill_info_to_catalog_entry(skill) for skill in skills
        ]
        if workspace_root is not None:
            for ws_skill in self.list_workspace_skills(
                workspace_root, workspace_id=workspace_id
            ):
                entries.append(skill_info_to_catalog_entry(ws_skill))
        if include_remote:
            for provider_id, resolver in remote_skill_resolvers.items():
                try:
                    descriptors = await resolver.list_skills()
                except Exception as exc:
                    logger.warning(
                        "[Skills] Failed to list remote skills from provider %s: %s",
                        provider_id,
                        exc,
                    )
                    continue
                for desc in descriptors:
                    if not _is_valid_skill_name(
                        desc.skill_id
                    ) or not _SKILL_NAME_RE.fullmatch(desc.skill_id):
                        continue
                    root_uri = build_skill_root_uri(
                        "remote", desc.skill_id, source_id=provider_id
                    )
                    entry_uri = build_skill_uri(
                        "remote",
                        desc.skill_id,
                        desc.entry_relative_path or "SKILL.md",
                        source_id=provider_id,
                    )
                    entries.append(
                        SkillCatalogEntry(
                            uri=root_uri,
                            entry_uri=entry_uri,
                            name=desc.skill_id,
                            description=desc.description,
                            source_type="remote",
                            source_id=provider_id,
                            source_label=f"remote:{provider_id}",
                            readonly=desc.readonly,
                            lifetime="remote",
                            remote_resolver=resolver,
                            resource_ref=ResourceRef(
                                "skill", "remote", provider_id, desc.skill_id
                            ),
                            active=True,
                        )
                    )
        deduped = {entry.uri: entry for entry in entries}
        return SkillCatalog(deduped.values())

    def is_sandbox_only_skill(self, name: str) -> bool:
        """Return True only when ``name`` exists solely as a live sandbox preset."""
        if not _is_valid_skill_name(name):
            return False
        skills_root = Path(self.skills_root)
        skill_dir = (
            next((e for e in skills_root.iterdir() if e.name == name), None)
            if skills_root.is_dir()
            else None
        )
        skill_md_exists = (
            skill_dir is not None
            and _normalize_skill_markdown_path(skill_dir, rename_legacy=False)
            is not None
        )
        if skill_md_exists or self.is_plugin_skill(name):
            return False

        from astrbot.core.astr_agent_runtime.computer.sandbox_registry import (
            sandbox_registry,
        )

        for instance in sandbox_registry.list_all_active():
            if any(preset.name == name for preset in instance.preset_skills):
                return True
        return False

    def is_plugin_skill(self, name: str) -> bool:
        return self._get_plugin_skill_dir(name) is not None

    def set_skill_active(self, name: str, active: bool) -> None:
        if not _is_valid_skill_name(name):
            raise ValueError(f"Invalid skill name: {name!r}")
        if self.is_sandbox_only_skill(name):
            raise PermissionError(
                "Sandbox preset skill cannot be enabled/disabled from local skill management."
            )
        skill = next(
            (entry for entry in self.list_skills() if entry.name == name), None
        )
        ref = skill.resource_ref if skill else ResourceRef("skill", "local", None, name)
        self.save_skill_switch(ref, active)

    @staticmethod
    def save_skill_switch(ref: ResourceRef, active: bool) -> None:
        """Store a skill switch from a synchronous install or SDK caller."""
        sp.put(
            ref.key, {"enabled": bool(active)}, scope=SETTINGS_SCOPE, scope_id="global"
        )

    def _remove_skill_from_sandbox_cache(self, name: str) -> None:
        cache = self._load_sandbox_skills_cache()
        skills = cache.get("skills", [])
        if not isinstance(skills, list):
            return

        filtered = [
            item
            for item in skills
            if not (
                isinstance(item, dict)
                and not item.get("plugin_dir")
                and str(item.get("name", "")).strip() == name
            )
        ]

        if len(filtered) != len(skills):
            cache["skills"] = filtered
            self._save_sandbox_skills_cache(cache)

    def delete_skill(self, name: str) -> None:
        if not _is_valid_skill_name(name):
            raise ValueError(f"Invalid skill name: {name!r}")

        if self.is_sandbox_only_skill(name):
            raise PermissionError(
                "Sandbox preset skill cannot be deleted from local skill management."
            )
        if self.is_plugin_skill(name):
            raise PermissionError(
                "Plugin-provided skill cannot be deleted from local skill management."
            )

        skills_root = Path(self.skills_root).resolve(strict=False)
        skill_dir = (
            next((e for e in skills_root.iterdir() if e.name == name), None)
            if skills_root.is_dir()
            else None
        )
        if skill_dir is not None:
            shutil.rmtree(skill_dir)

        # Ensure UI consistency even when there is no active sandbox session
        # to refresh cache from runtime side.
        self._remove_skill_from_sandbox_cache(name)

        ref = ResourceRef("skill", "local", None, name)
        sp.remove(ref.key, scope=SETTINGS_SCOPE, scope_id="global")

    def install_skill_from_zip(
        self,
        zip_path: str,
        *,
        overwrite: bool = True,
        skill_name_hint: str | None = None,
    ) -> str:
        zip_path_obj = Path(zip_path)
        if not zip_path_obj.exists():
            raise FileNotFoundError(f"Zip file not found: {zip_path}")
        if not zipfile.is_zipfile(zip_path):
            raise ValueError("Uploaded file is not a valid zip archive.")

        installed_skills = []

        with zipfile.ZipFile(zip_path) as zf:
            names = [
                name
                for name in (entry.replace("\\", "/") for entry in zf.namelist())
                if name and not _is_ignored_zip_entry(name)
            ]
            file_names = [name for name in names if name and not name.endswith("/")]
            if not file_names:
                raise ValueError("Zip archive is empty.")

            has_root_skill_md = any(
                len(parts := PurePosixPath(name).parts) == 1
                and parts[0] in {"SKILL.md", "skill.md"}
                for name in file_names
            )
            root_mode = has_root_skill_md

            archive_skill_name = None
            if skill_name_hint is not None:
                archive_skill_name = _normalize_skill_name(skill_name_hint)
                if archive_skill_name and (
                    archive_skill_name in {".", ".."}
                    or not _SKILL_NAME_RE.fullmatch(archive_skill_name)
                ):
                    raise ValueError("Invalid skill name.")

            for name in names:
                if not name:
                    continue
                if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
                    raise ValueError("Zip archive contains absolute paths.")
                parts = PurePosixPath(name).parts
                if ".." in parts:
                    raise ValueError("Zip archive contains invalid relative paths.")

            if not root_mode and not overwrite:
                top_dirs = {PurePosixPath(n).parts[0] for n in file_names if n.strip()}
                conflict_dirs: list[str] = []
                for src_dir_name in top_dirs:
                    if (
                        f"{src_dir_name}/SKILL.md" not in file_names
                        and f"{src_dir_name}/skill.md" not in file_names
                    ):
                        continue

                    candidate_name = _normalize_skill_name(src_dir_name)
                    if (
                        not candidate_name
                        or candidate_name in {".", ".."}
                        or not _SKILL_NAME_RE.fullmatch(candidate_name)
                    ):
                        continue

                    if archive_skill_name and len(top_dirs) == 1:
                        target_name = archive_skill_name
                    else:
                        target_name = candidate_name

                    dest_dir = Path(self.skills_root) / target_name
                    if dest_dir.exists():
                        conflict_dirs.append(str(dest_dir))

                if conflict_dirs:
                    raise FileExistsError(
                        "One or more skills from the archive already exist and "
                        "overwrite=False. No skills were installed. Conflicting "
                        f"paths: {', '.join(conflict_dirs)}"
                    )

            with tempfile.TemporaryDirectory(dir=get_astrbot_temp_path()) as tmp_dir:
                for member in zf.infolist():
                    member_name = member.filename.replace("\\", "/")
                    if not member_name or _is_ignored_zip_entry(member_name):
                        continue
                    zf.extract(member, tmp_dir)

                if root_mode:
                    archive_hint = _normalize_skill_name(
                        archive_skill_name or zip_path_obj.stem
                    )
                    if (
                        not archive_hint
                        or archive_hint in {".", ".."}
                        or not _SKILL_NAME_RE.fullmatch(archive_hint)
                    ):
                        raise ValueError("Invalid skill name.")
                    skill_name = archive_hint

                    src_dir = Path(tmp_dir)
                    normalized_path = _normalize_skill_markdown_path(src_dir)
                    if normalized_path is None:
                        raise ValueError(
                            "SKILL.md not found in the root of the zip archive."
                        )

                    dest_dir = Path(self.skills_root) / skill_name
                    if dest_dir.exists() and overwrite:
                        shutil.rmtree(dest_dir)
                    elif dest_dir.exists() and not overwrite:
                        raise FileExistsError(f"Skill {skill_name} already exists.")

                    shutil.move(str(src_dir), str(dest_dir))
                    self.save_skill_switch(
                        ResourceRef("skill", "local", None, skill_name), True
                    )
                    installed_skills.append(skill_name)

                else:
                    top_dirs = {
                        PurePosixPath(n).parts[0] for n in file_names if n.strip()
                    }

                    for archive_root_name in top_dirs:
                        archive_root_name_normalized = _normalize_skill_name(
                            archive_root_name
                        )

                        if (
                            f"{archive_root_name}/SKILL.md" not in file_names
                            and f"{archive_root_name}/skill.md" not in file_names
                        ):
                            continue

                        if archive_skill_name and len(top_dirs) == 1:
                            skill_name = archive_skill_name
                        else:
                            skill_name = archive_root_name_normalized

                        if skill_name in {
                            ".",
                            "..",
                            "",
                        } or not _SKILL_NAME_RE.fullmatch(skill_name):
                            continue

                        src_dir = Path(tmp_dir) / archive_root_name
                        normalized_path = _normalize_skill_markdown_path(src_dir)
                        if normalized_path is None:
                            continue

                        dest_dir = Path(self.skills_root) / skill_name
                        if dest_dir.exists():
                            if not overwrite:
                                raise FileExistsError(
                                    f"Skill {skill_name} already exists."
                                )
                            shutil.rmtree(dest_dir)

                        shutil.move(str(src_dir), str(dest_dir))
                        self.save_skill_switch(
                            ResourceRef("skill", "local", None, skill_name), True
                        )
                        installed_skills.append(skill_name)

        if not installed_skills:
            raise ValueError(
                "No valid SKILL.md found in any folder of the zip archive."
            )

        return ", ".join(installed_skills)
