from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import uuid
import zipfile
from collections import Counter
from collections.abc import Iterator
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from urllib.parse import quote

import yaml

from astrbot.core import logger
from astrbot.core.resource_settings import (
    LEGACY_SKILLS_KEY,
    SETTINGS_SCOPE,
    ResourceRef,
)
from astrbot.core.storage import sp
from astrbot.core.utils.archive import (
    is_safe_path_component,
    normalize_zip_entry,
    path_lock,
    replace_dir_with_rollback,
    safe_extract_zip,
    staging_dir,
)
from astrbot.core.utils.astrbot_path import (
    get_astrbot_builtin_plugin_path,
    get_astrbot_data_path,
    get_astrbot_plugin_path,
    get_astrbot_skills_path,
    get_astrbot_temp_path,  # noqa: F401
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
    return parts[0] == "__MACOSX" or parts[-1] == ".DS_Store"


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

    @property
    def resource_ref(self) -> ResourceRef:
        if self.source_type == "plugin":
            return ResourceRef(
                "skill", "plugin", self.plugin_id or self.plugin_name, self.name
            )
        if self.source_type in {"sandbox_only", "workspace"}:
            return ResourceRef(
                "skill",
                "sandbox" if self.source_type == "sandbox_only" else "workspace",
                None,
                self.name,
            )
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


# Regex for sanitizing paths used in prompt examples — only allow
# safe path characters to prevent prompt injection via crafted skill paths.
_SAFE_PATH_RE = re.compile(r"[^\w./ ,()'\-]", re.UNICODE)
_WINDOWS_DRIVE_PATH_RE = re.compile(r"^[A-Za-z]:(?:/|\\)")
_WINDOWS_UNC_PATH_RE = re.compile(r"^(//|\\\\)[^/\\]+[/\\][^/\\]+")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1F\x7F]")


def _is_windows_prompt_path(path: str) -> bool:
    if os.name != "nt":
        return False
    return bool(_WINDOWS_DRIVE_PATH_RE.match(path) or _WINDOWS_UNC_PATH_RE.match(path))


def _sanitize_prompt_path_for_prompt(path: str) -> str:
    if not path:
        return ""

    if _WINDOWS_DRIVE_PATH_RE.match(path) or _WINDOWS_UNC_PATH_RE.match(path):
        path = path.replace("\\", "/")

    drive_prefix = ""
    if _WINDOWS_DRIVE_PATH_RE.match(path):
        drive_prefix = path[:2]
        path = path[2:]

    path = path.replace("`", "")
    path = _CONTROL_CHARS_RE.sub("", path)
    sanitized = _SAFE_PATH_RE.sub("", path)
    return f"{drive_prefix}{sanitized}"


def _sanitize_prompt_description(description: str) -> str:
    description = description.replace("`", "")
    description = _CONTROL_CHARS_RE.sub(" ", description)
    description = " ".join(description.split())
    return description


def _sanitize_skill_display_name(name: str) -> str:
    if _SKILL_NAME_RE.fullmatch(name):
        return name
    return "<invalid_skill_name>"


def _build_skill_read_command_example(path: str) -> str:
    if path == "<skills_root>/<skill_name>/SKILL.md":
        return f"cat {path}"
    if _is_windows_prompt_path(path):
        # Prompt examples always use forward slashes regardless of the host
        # OS (os.path.normpath would emit backslashes on Windows).
        command = "type"
        path_arg = '"' + path.replace("\\", "/") + '"'
    else:
        command = "cat"
        path_arg = shlex.quote(path)
    return f"{command} {path_arg}"


def build_skills_prompt(skills: list[SkillInfo]) -> str:
    """Build the skills section of the system prompt.

    Args:
        skills: Available skills, which may share a name across sources.

    Returns:
        The skill inventory with file paths and source labels for shared names.
    """
    skills_lines: list[str] = []
    example_path = ""
    name_counts = Counter(skill.name for skill in skills)
    for skill in skills:
        display_name = _sanitize_skill_display_name(skill.name)
        if name_counts[skill.name] > 1:
            ref = skill.resource_ref
            source = quote(ref.source_id or ref.source, safe="/")
            display_name += f" ({source})"

        description = skill.description or "No description"
        if skill.source_type in {"sandbox_only", "workspace"}:
            description = _sanitize_prompt_description(description)
            if not description:
                description = "Read SKILL.md for details."

        if skill.source_type == "sandbox_only":
            # Prefer the actual path from sandbox cache if available
            rendered_path = _sanitize_prompt_path_for_prompt(skill.path)
            if not rendered_path:
                rendered_path = _default_sandbox_skill_path(skill.name)
        else:
            rendered_path = _sanitize_prompt_path_for_prompt(skill.path)
            if not rendered_path:
                rendered_path = "<skills_root>/<skill_name>/SKILL.md"

        skills_lines.append(
            f"- **{display_name}**: {description}\n  File: `{rendered_path}`"
        )
        if not example_path:
            example_path = rendered_path
    skills_block = "\n".join(skills_lines)
    # Sanitize example_path — it may originate from sandbox cache (untrusted)
    if example_path == "<skills_root>/<skill_name>/SKILL.md":
        example_path = "<skills_root>/<skill_name>/SKILL.md"
    else:
        example_path = _sanitize_prompt_path_for_prompt(example_path)
        example_path = example_path or "<skills_root>/<skill_name>/SKILL.md"
    example_command = _build_skill_read_command_example(example_path)

    return (
        "## Skills\n\n"
        "You have specialized skills — reusable instruction bundles stored "
        "in `SKILL.md` files. Each skill has a **name** and a **description** "
        "that tells you what it does and when to use it.\n\n"
        "### Available skills\n\n"
        f"{skills_block}\n\n"
        "### Skill rules\n\n"
        "1. **Discovery** — The list above is the complete skill inventory "
        "for this session. Full instructions are in the referenced "
        "`SKILL.md` file.\n"
        "2. **When to trigger** — Use a skill if the user names it "
        "explicitly, or if the task clearly matches the skill's description. "
        "*Never silently skip a matching skill* — either use it or briefly "
        "explain why you chose not to.\n"
        "3. **Mandatory grounding** — Before executing any skill you MUST "
        "first read its `SKILL.md` in full using the **absolute path** "
        "shown above. Use an available, permitted file-reading tool first, "
        "or an available, permitted shell command compatible with the "
        f"current runtime shell (e.g. `{example_command}`). "
        "Never rely on memory or assumptions about a skill's content.\n"
        "4. **Progressive disclosure** — Load only what is directly "
        "referenced from `SKILL.md`:\n"
        "   - If `scripts/` exist, prefer running or patching them over "
        "rewriting code from scratch.\n"
        "   - If `assets/` or templates exist, reuse them.\n"
        "   - Do NOT bulk-load every file in the skill directory.\n"
        "5. **Coordination** — When multiple skills apply, pick the minimal "
        "set needed. Announce which skill(s) you are using and why "
        "(one short line). Prefer `astrbot_*` tools when running skill "
        "scripts.\n"
        "6. **Context hygiene** — Avoid deep reference chasing; open only "
        "files that are directly linked from `SKILL.md`.\n"
        "7. **Failure handling** — If a skill cannot be applied, state the "
        "issue clearly and continue with the best alternative.\n"
    )


def discover_local_skills(
    installation: Path, default_name: str, *, sdk: bool = False
) -> dict[str, Path]:
    """Discover Skills without importing the plugin or modifying its files.

    Args:
        installation: Installed plugin directory, including built-in plugins.
        default_name: Name for a Skill defined directly under skills/.
        sdk: Enforce the SDK's portable names and single-root layout.

    Returns:
        Skill names mapped to their original directories.
    """
    root = installation / "skills"
    skills = {}
    try:
        if not root.is_dir() or (sdk and (root.is_symlink() or root.is_junction())):
            return {}
        direct = _normalize_skill_markdown_path(root, rename_legacy=False)
        candidates = [(default_name, root)] if direct else []
        if not sdk or not direct:
            candidates.extend((path.name, path) for path in sorted(root.iterdir()))
    except OSError as exc:
        logger.warning("Cannot discover plugin Skills in %s: %s", root, exc)
        return {}

    for name, directory in candidates:
        try:
            if not directory.is_dir() or not _SKILL_NAME_RE.fullmatch(name):
                continue
            if sdk:
                from astrbot_plugin.errors import InvalidRequest
                from astrbot_plugin.resources import validate_skill_name

                try:
                    validate_skill_name(name)
                except InvalidRequest:
                    continue
                if directory.is_symlink() or directory.is_junction():
                    continue
            entry = _normalize_skill_markdown_path(directory, rename_legacy=False)
            if entry and entry.is_file() and not (sdk and entry.is_symlink()):
                skills.setdefault(name, directory)
        except OSError as exc:
            logger.warning(
                "Skip unreadable plugin Skill directory %s: %s", directory, exc
            )
    return skills


def iter_plugin_skill_roots(
    plugins_root: Path,
    plugin_skills: list[SkillInfo] | None = None,
) -> Iterator[tuple[str, str | None, Path]]:
    """Resolve the roots visible to the inventory and restricted file tools.

    Args:
        plugins_root: Directory containing local plugin installations.
        plugin_skills: Session-authorized contributions, or None for inventory.

    Yields:
        Installation, optional Skill name and directory. Native plugins retain
        their entire skills/ root. SDK access is limited to individual Skills.
    """
    from astrbot.core.star.sdk_plugin_metadata import is_sdk_plugin_dir
    from astrbot.core.star.star import PluginRuntimeKind, star_registry

    registered = {p.root_dir_name: p for p in star_registry if p.root_dir_name}
    authorized = (
        {(s.plugin_name, s.plugin_id, s.name) for s in plugin_skills if s.active}
        if plugin_skills is not None
        else None
    )
    try:
        installations = (
            {p.name for p in plugins_root.iterdir()} if plugins_root.is_dir() else set()
        )
    except OSError as exc:
        logger.warning("Cannot list plugin directory %s: %s", plugins_root, exc)
        installations = set()

    # External slots never fall back to local files with the same name.
    installations.update(
        name for name, plugin in registered.items() if not plugin.reserved
    )
    for installation in sorted(installations):
        plugin = registered.get(installation)
        root = plugins_root / installation
        if not plugin or plugin.runtime_kind != PluginRuntimeKind.SDK:
            try:
                # A failed SDK installation must not bypass the grant check.
                if (root / "skills").is_dir() and (
                    plugin is not None or not is_sdk_plugin_dir(root)
                ):
                    yield installation, None, root / "skills"
                elif plugin is not None and not plugin.reserved:
                    plugin.skills = {}
            except OSError as exc:
                logger.warning("Skip unreadable plugin directory %s: %s", root, exc)
            continue
        skills = plugin.skills
        if not plugin.activated or skills is None:
            continue
        if not plugin._external:
            # Local edits are visible without reconnecting the Runner.
            discovered = discover_local_skills(root, plugin.name or "", sdk=True)
            # A concurrent shutdown may have withdrawn the grant during I/O.
            if plugin.skills is skills and discovered != skills:
                plugin.skills = discovered
        for name, directory in sorted((plugin.skills or {}).items()):
            if (
                authorized is not None
                and (installation, plugin.plugin_id, name) not in authorized
            ):
                continue
            if plugin._external:
                try:
                    if directory.resolve(strict=True) != directory.absolute():
                        continue
                    entry = _normalize_skill_markdown_path(
                        directory, rename_legacy=False
                    )
                    if entry is None or entry.is_symlink() or not entry.is_file():
                        continue
                except OSError as exc:
                    logger.warning("Cannot read cached Skill %s: %s", directory, exc)
                    continue
            yield installation, name, directory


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
        from astrbot.core.star.star import star_registry

        builtin_plugins_root = Path(get_astrbot_builtin_plugin_path())
        registered = {p.root_dir_name: p for p in star_registry if p.root_dir_name}
        plugin_dirs: list[tuple[str, str | None, Path, bool]] = [
            (name, None, builtin_plugins_root / name / "skills", True)
            for name, plugin in sorted(registered.items())
            if plugin.reserved
        ]
        plugin_dirs.extend(
            (installation, name, root, False)
            for installation, name, root in iter_plugin_skill_roots(
                Path(self.plugins_root)
            )
        )
        result = []
        for installation, name, directory, preset in plugin_dirs:
            if name is not None:
                result.append((name, installation, directory, preset))
                continue
            skills = discover_local_skills(directory.parent, installation)
            if plugin := registered.get(installation):
                plugin.skills = skills
            result.extend(
                (name, installation, path, preset) for name, path in skills.items()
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
        self, workspace_root: str | Path | None
    ) -> list[SkillInfo]:
        """List request-scoped skills from a session workspace.

        Args:
            workspace_root: The current session workspace directory.

        Returns:
            Skills discovered under ``<workspace_root>/skills``.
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
        cache = self._load_sandbox_skills_cache()
        skills = cache.get("skills", [])
        count = len(skills) if isinstance(skills, list) else 0
        return {
            "exists": os.path.exists(self.sandbox_skills_cache_path),
            "ready": count > 0,
            "count": count,
            "updated_at": cache.get("updated_at"),
        }

    def list_skills(
        self,
        *,
        active_only: bool = False,
        runtime: str = "local",
        show_sandbox_path: bool = True,
        include_same_names: bool = False,
    ) -> list[SkillInfo]:
        """List all skills.

        show_sandbox_path: If True and runtime is "sandbox",
            return the path as it would appear in the sandbox environment,
            otherwise return the local filesystem path.
        """
        from astrbot.core.star.star import PluginRuntimeKind, star_registry

        skill_configs = self._legacy_switches()
        scoped = {
            row.key: row.value["val"] for row in sp.range_get(SETTINGS_SCOPE, "global")
        }
        plugins = {
            entry.root_dir_name: entry for entry in star_registry if entry.root_dir_name
        }
        skills_by_name: dict[str, SkillInfo] = {}

        sandbox_cached_paths: dict[tuple[str, str], str] = {}
        sandbox_cached_descriptions: dict[str, str] = {}
        cache_for_paths = self._load_sandbox_skills_cache()
        for item in cache_for_paths.get("skills", []):
            if not isinstance(item, dict):
                continue
            name = str(item.get("name", "") or "").strip()
            if not _is_valid_skill_name(name) or not _SKILL_NAME_RE.fullmatch(name):
                continue
            plugin_dir = item.get("plugin_dir", "")
            if not isinstance(plugin_dir, str) or (
                plugin_dir and not re.fullmatch(r"[0-9a-f]{64}", plugin_dir)
            ):
                continue
            sandbox_cached_paths[(plugin_dir, name)] = (
                _normalize_cached_sandbox_skill_path(
                    name, str(item.get("path", "") or ""), plugin_dir
                )
            )
            if not plugin_dir:
                sandbox_cached_descriptions[name] = str(
                    item.get("description", "") or ""
                )

        claimed_sandbox_names: set[str] = set()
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
            claimed_sandbox_names.add(skill_name)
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
            sandbox_exists = (
                runtime == "sandbox" and skill_name in sandbox_cached_descriptions
            )
            source_type = "both" if sandbox_exists else "local_only"
            source_label = "synced" if sandbox_exists else "local"
            if runtime == "sandbox" and show_sandbox_path:
                path_str = sandbox_cached_paths.get(
                    ("", skill_name)
                ) or _default_sandbox_skill_path(skill_name)
            else:
                path_str = str(skill_md)
            path_str = path_str.replace("\\", "/")
            skills_by_name[ref.key if include_same_names else skill_name] = SkillInfo(
                name=skill_name,
                description=description,
                path=path_str,
                active=active,
                source_type=source_type,
                source_label=source_label,
                local_exists=True,
                sandbox_exists=sandbox_exists,
            )

        for (
            skill_name,
            plugin_name,
            skill_dir,
            preset,
        ) in self._iter_plugin_skill_dirs():
            plugin = plugins.get(plugin_name)
            plugin_id = plugin.plugin_id if plugin else None
            ref = ResourceRef("skill", "plugin", plugin_id or plugin_name, skill_name)
            if (ref.key if include_same_names else skill_name) in skills_by_name:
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
            if cache_for_paths["version"] == 1:
                # A flat cache can still contain copies uploaded by old sync code.
                claimed_sandbox_names.add(skill_name)
            active = scoped.get(ref.key, {}).get(
                "enabled", skill_configs.get(skill_name, {}).get("active", True)
            )
            if active_only and not active:
                continue
            description = ""
            try:
                if plugin and plugin.runtime_kind == PluginRuntimeKind.SDK:
                    from astrbot_plugin.resources import read_skill_description

                    description = read_skill_description(skill_md)
                else:
                    content = skill_md.read_text(encoding="utf-8")
                    description = _parse_frontmatter_description(content)
            except Exception:
                description = ""
            sandbox_dir = sandbox_skill_directory(skill_name, ref.source_id)
            cached_path = sandbox_cached_paths.get(
                (sandbox_dir.parent.name, skill_name)
            )
            sandbox_exists = runtime == "sandbox" and cached_path is not None
            if runtime == "sandbox" and show_sandbox_path:
                path_str = cached_path or _default_sandbox_skill_path(sandbox_dir)
            else:
                path_str = str(skill_md)
            skills_by_name[ref.key if include_same_names else skill_name] = SkillInfo(
                name=skill_name,
                description=description,
                path=path_str.replace("\\", "/"),
                active=active,
                source_type="plugin",
                source_label=plugin_name,
                local_exists=True,
                sandbox_exists=sandbox_exists,
                plugin_name=plugin_name,
                plugin_id=plugin_id,
                readonly=True,
                preset=preset,
            )

        if runtime == "sandbox":
            for skill_name, description in sandbox_cached_descriptions.items():
                if skill_name in claimed_sandbox_names or (
                    not include_same_names and skill_name in skills_by_name
                ):
                    continue
                ref = ResourceRef("skill", "sandbox", None, skill_name)
                # For sandbox_only skills, show_sandbox_path is implicitly True
                # since there is no local path to show. Always prefer the
                # actual path from sandbox cache.
                path_str = sandbox_cached_paths[("", skill_name)]
                skills_by_name[ref.key if include_same_names else skill_name] = (
                    SkillInfo(
                        name=skill_name,
                        description=description,
                        path=path_str.replace("\\", "/"),
                        active=True,
                        source_type="sandbox_only",
                        source_label="sandbox_preset",
                        local_exists=False,
                        sandbox_exists=True,
                    )
                )

        return sorted(skills_by_name.values(), key=lambda skill: skill.name)

    def is_sandbox_only_skill(self, name: str) -> bool:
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
        if skill_md_exists:
            return False
        cache = self._load_sandbox_skills_cache()
        skills = cache.get("skills", [])
        if not isinstance(skills, list):
            return False
        for item in skills:
            if not isinstance(item, dict):
                continue
            if not item.get("plugin_dir") and str(item.get("name", "")).strip() == name:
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

        def _is_valid_name(name: str | None) -> bool:
            return bool(
                name and _SKILL_NAME_RE.fullmatch(name) and is_safe_path_component(name)
            )

        archive_skill_name = (
            _normalize_skill_name(skill_name_hint)
            if skill_name_hint is not None
            else None
        )
        if archive_skill_name and not _is_valid_name(archive_skill_name):
            raise ValueError("Invalid skill name.")

        with zipfile.ZipFile(zip_path) as zf:
            file_names = [
                norm
                for member in zf.infolist()
                if (norm := normalize_zip_entry(member))
                and not _is_ignored_zip_entry(norm)
                and not (member.is_dir() or member.filename.endswith(("/", "\\")))
            ]

            if not file_names:
                raise ValueError("Zip archive is empty.")

            file_name_set = set(file_names)
            root_mode = "SKILL.md" in file_name_set or "skill.md" in file_name_set
            skills_root = Path(self.skills_root)

            with (
                path_lock(skills_root),
                staging_dir(skills_root, ".skill-stage-", backup_name="backups") as (
                    staging_root,
                    backups_dir,
                ),
            ):
                payload_dir = staging_root / "payload"
                safe_extract_zip(
                    zf,
                    payload_dir,
                    entry_filter=lambda name: not _is_ignored_zip_entry(name),
                )

                plan: list[tuple[Path, str, Path]] = []
                if root_mode:
                    skill_name = _normalize_skill_name(
                        archive_skill_name or zip_path_obj.stem
                    )
                    if not _is_valid_name(skill_name):
                        raise ValueError("Invalid skill name.")
                    md_path = _normalize_skill_markdown_path(payload_dir)
                    if md_path is None or not md_path.is_file():
                        raise ValueError(
                            "SKILL.md not found in the root of the zip archive."
                        )
                    plan.append((payload_dir, skill_name, skills_root / skill_name))
                else:
                    top_dirs = sorted({name.split("/", 1)[0] for name in file_names})
                    for root_name in top_dirs:
                        if (
                            f"{root_name}/SKILL.md" not in file_name_set
                            and f"{root_name}/skill.md" not in file_name_set
                        ):
                            continue
                        skill_name = (
                            archive_skill_name
                            if archive_skill_name and len(top_dirs) == 1
                            else _normalize_skill_name(root_name)
                        )
                        src_dir = payload_dir / root_name
                        md_path = (
                            _normalize_skill_markdown_path(src_dir)
                            if _is_valid_name(skill_name)
                            else None
                        )
                        if md_path is not None and md_path.is_file():
                            plan.append((src_dir, skill_name, skills_root / skill_name))

                if not plan:
                    raise ValueError(
                        "No valid SKILL.md found in any folder of the zip archive."
                    )

                seen_targets: set[str] = set()
                for _, skill_name, _ in plan:
                    key = skill_name.casefold()
                    if key in seen_targets:
                        raise FileExistsError(f"Skill {skill_name} already exists.")
                    seen_targets.add(key)

                if not overwrite:
                    conflicts = [
                        str(dest)
                        for _, _, dest in plan
                        if dest.exists() or dest.is_symlink()
                    ]
                    if conflicts:
                        if root_mode:
                            raise FileExistsError(f"Skill {plan[0][1]} already exists.")
                        raise FileExistsError(
                            "One or more skills from the archive already exist and "
                            "overwrite=False. No skills were installed. Conflicting "
                            f"paths: {', '.join(conflicts)}"
                        )

                for _, _, dest in plan:
                    if (dest.exists() or dest.is_symlink()) and (
                        dest.is_symlink() or not dest.is_dir()
                    ):
                        raise NotADirectoryError(
                            f"Target path is not a directory: {dest}"
                        )

                missing = object()
                with ExitStack() as stack:
                    for src_dir, skill_name, dest_dir in plan:
                        stack.enter_context(
                            replace_dir_with_rollback(
                                src_dir,
                                dest_dir,
                                backup_dir=backups_dir / skill_name
                                if overwrite
                                else None,
                                label=f"Skill '{skill_name}'",
                            )
                        )
                    saved: list[tuple[str, object]] = []
                    try:
                        for _, skill_name, _ in plan:
                            ref = ResourceRef("skill", "local", None, skill_name)
                            prev = sp.get(
                                ref.key,
                                missing,
                                scope=SETTINGS_SCOPE,
                                scope_id="global",
                            )
                            saved.append((ref.key, prev))
                            self.save_skill_switch(ref, True)
                    except BaseException:
                        for key, prev in reversed(saved):
                            try:
                                if prev is missing:
                                    sp.remove(
                                        key, scope=SETTINGS_SCOPE, scope_id="global"
                                    )
                                else:
                                    sp.put(
                                        key,
                                        prev,
                                        scope=SETTINGS_SCOPE,
                                        scope_id="global",
                                    )
                            except BaseException as exc:
                                logger.warning(
                                    "Failed to roll back skill switch %s: %s", key, exc
                                )
                        raise
                return ", ".join(name for _, name, _ in plan)
