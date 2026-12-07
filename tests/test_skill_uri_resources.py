"""Focused tests for astrbot:// Skill URI parsing, catalog, on-demand read/upload, multi-sandbox isolation, and legacy ambiguity."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import MagicMock

import pytest

from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.agent.runtime import AgentPermissions
from astrbot.core.astr_agent_runtime.computer import computer_client
from astrbot.core.astr_agent_runtime.computer.booters.base import ComputerBooter
from astrbot.core.astr_agent_runtime.computer.sandbox_registry import (
    SandboxPresetSkill,
    sandbox_registry,
)
from astrbot.core.astr_agent_runtime.context import AstrAgentContext
from astrbot.core.astr_agent_runtime.tools.computer_tools import fs as fs_tools
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.resource_settings import without_sandbox_skill_selections
from astrbot.core.skills import skill_manager
from astrbot.core.skills.skill_manager import SkillManager
from astrbot.core.skills.skill_uri import (
    AmbiguousSkillSelectionError,
    RemoteSkillDescriptor,
    SkillCatalog,
    build_managed_sandbox_skill_path,
    normalize_plugin_uri_id,
    parse_skill_uri,
    remote_skill_resolvers,
    resolve_skill_selections,
    skill_info_to_catalog_entry,
    workspace_registry,
)
from astrbot.core.star import agent_capabilities
from astrbot.core.star import star as star_module
from astrbot.core.star.context import Context
from astrbot.core.star.star import StarMetadata
from astrbot.dashboard.services.skills_service import SkillsService


class _FakeSandboxPython:
    def __init__(self, root: Path) -> None:
        self.root = root

    async def exec(self, script: str) -> dict:
        proc = await asyncio.to_thread(
            subprocess.run,
            [sys.executable, "-c", script],
            cwd=self.root,
            capture_output=True,
            text=True,
            timeout=10,
        )
        if proc.returncode != 0:
            return {"data": {"error": proc.stderr.strip(), "output": {"text": ""}}}
        return {"data": {"error": "", "output": {"text": proc.stdout}}}


class _FakeSandboxShell:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.commands: list[str] = []

    async def exec(self, command: str, **kwargs) -> dict:
        _ = kwargs
        self.commands.append(command)
        return {"success": True, "stdout": "", "stderr": "", "exit_code": 0}


class _FakeSandboxBooter:
    def __init__(self, root: Path, *, is_available: bool = True) -> None:
        self.root = root
        self.is_available = is_available
        self.python = _FakeSandboxPython(root)
        self.shell = _FakeSandboxShell(root)
        self.uploads: list[tuple[str, bytes]] = []
        self.shutdown_called = False

    async def available(self) -> bool:
        return self.is_available

    async def upload_file(self, path: str, file_name: str) -> dict:
        data = Path(path).read_bytes()
        self.uploads.append((file_name, data))
        target = self.root / file_name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return {
            "success": True,
            "file_path": f"/workspace/{file_name}",
        }

    async def shutdown(self, **kwargs) -> None:
        _ = kwargs
        self.shutdown_called = True
        self.is_available = False


class _MemoryRemoteResolver:
    def __init__(self, files: dict[tuple[str, str], bytes]) -> None:
        self.files = files
        self.read_calls: list[tuple[str, str]] = []

    async def list_skills(self) -> list[RemoteSkillDescriptor]:
        names = sorted({skill_id for skill_id, _ in self.files})
        return [
            RemoteSkillDescriptor(skill_id=name, description=f"Remote {name}")
            for name in names
        ]

    async def read_file(self, skill_id: str, relative_path: str) -> bytes:
        self.read_calls.append((skill_id, relative_path))
        key = (skill_id, relative_path)
        if key not in self.files:
            raise FileNotFoundError(f"Missing remote file: {skill_id}/{relative_path}")
        return self.files[key]


@pytest.fixture(autouse=True)
def _clean_registries(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    sandbox_registry.clear()
    workspace_registry.clear()
    remote_skill_resolvers.clear()
    computer_client.session_booter.clear()

    builtin_root = tmp_path / "_empty_builtin_plugins"
    builtin_root.mkdir(exist_ok=True)
    monkeypatch.setattr(
        skill_manager, "get_astrbot_builtin_plugin_path", lambda: str(builtin_root)
    )
    yield
    sandbox_registry.clear()
    workspace_registry.clear()
    remote_skill_resolvers.clear()
    computer_client.session_booter.clear()


def _make_tool_context(
    *,
    umo: str = "platform:PrivateMessage:user-secret-42",
    role: str = "member",
    runtime: str = "sandbox",
    require_admin: bool = True,
    skill_catalog: SkillCatalog | None = None,
) -> ContextWrapper[AstrAgentContext]:
    cfg = {
        "provider_settings": {
            "computer_use_runtime": runtime,
            "computer_use_require_admin": require_admin,
        }
    }
    ctx = MagicMock(spec=Context)
    ctx.get_config.side_effect = lambda umo=None: cfg
    ctx._db = None
    event = MagicMock(spec=AstrMessageEvent)
    event.unified_msg_origin = umo
    event.role = role
    event.get_sender_id.return_value = "user-42"
    agent_ctx = AstrAgentContext(
        context=ctx,
        event=event,
        permissions=AgentPermissions(role=role),  # type: ignore[arg-type]
        skill_catalog=skill_catalog,
    )
    return ContextWrapper(context=agent_ctx)


# ---------------------------------------------------------------------------
# 1. URI protocol parsing and security invariants
# ---------------------------------------------------------------------------


def test_parse_skill_uri_accepts_all_registered_source_handlers():
    cases = [
        (
            "astrbot://skill/data/my-skill/SKILL.md",
            "data",
            None,
            "my-skill",
            "SKILL.md",
        ),
        (
            "astrbot://skill/plugin/astrbot/pdf/scripts/render.py",
            "plugin",
            "astrbot",
            "pdf",
            "scripts/render.py",
        ),
        (
            "astrbot://skill/workspace/ws-123/project-review/SKILL.md",
            "workspace",
            "ws-123",
            "project-review",
            "SKILL.md",
        ),
        (
            "astrbot://skill/sandbox/sbx-123/browser/assets/logo.png",
            "sandbox",
            "sbx-123",
            "browser",
            "assets/logo.png",
        ),
        (
            "astrbot://skill/remote/acme-hub/summarizer/SKILL.md",
            "remote",
            "acme-hub",
            "summarizer",
            "SKILL.md",
        ),
    ]
    for raw, src_type, src_id, skill_id, rel in cases:
        parsed = parse_skill_uri(raw)
        assert parsed.source_type == src_type
        assert parsed.source_id == src_id
        assert parsed.skill_id == skill_id
        assert parsed.relative_path == rel
        assert parsed.uri == raw


@pytest.mark.parametrize(
    "bad_uri",
    [
        "astrbot://other/data/my-skill/SKILL.md",
        "astrbot://skill/http/example.com/SKILL.md",
        "astrbot://skill/file/etc/passwd",
        "astrbot://skill/data/my-skill",
        "astrbot://skill/data/my-skill/",
        "astrbot://skill/data/my-skill/../secret.txt",
        "astrbot://skill/data/my-skill/./SKILL.md",
        "astrbot://skill/data/my-skill/scripts/%2e%2e/secret.txt",
        "astrbot://skill/data/my-skill/scripts%2frender.py",
        "astrbot://skill/data/my-skill/scripts%5crender.py",
        "astrbot://skill/data/my-skill/scripts\\render.py",
        "astrbot://skill/data/my-skill/SKILL.md?raw=1",
        "astrbot://skill/data/my-skill/SKILL.md#section",
        "astrbot://skill/data/my-skill/a//b.py",
        "astrbot://skill/plugin/astrbot/pdf",
        "astrbot://skill/remote/169.254.169.254:80/meta/SKILL.md",
        "astrbot://skill/remote/http:%2f%2fevil/meta/SKILL.md",
        "astrbot://skill/data/my-skill/SKILL.md\nrm -rf /",
    ],
)
def test_parse_skill_uri_rejects_traversal_encoding_and_unregistered_handlers(
    bad_uri: str,
):
    with pytest.raises(ValueError):
        parse_skill_uri(bad_uri)


def test_opaque_ids_never_embed_umo_and_ephemeral_uris_stripped_from_persona():
    raw_umo = "qq_official:GroupMessage:secret-openid-99887766"
    ws_id = workspace_registry.get_or_register(Path("/tmp") / "ws_a")
    assert ws_id.startswith("ws-")
    assert "secret-openid" not in ws_id

    booter = _FakeSandboxBooter(Path("/tmp"))
    inst = sandbox_registry.register(raw_umo, cast(ComputerBooter, booter))
    assert inst.sandbox_id.startswith("sbx-")
    assert "secret-openid" not in inst.sandbox_id
    assert "qq_official" not in inst.sandbox_id

    saved = without_sandbox_skill_selections(
        [
            "astrbot://skill/data/my-skill",
            f"astrbot://skill/workspace/{ws_id}/review/SKILL.md",
            f"astrbot://skill/sandbox/{inst.sandbox_id}/browser/SKILL.md",
            {"kind": "skill", "source": "sandbox", "items": ["browser"]},
            {"kind": "skill", "source": "workspace", "items": ["review"]},
            {"kind": "skill", "source": "local", "items": ["my-skill"]},
        ]
    )
    assert saved == [
        "astrbot://skill/data/my-skill",
        {"kind": "skill", "source": "local", "items": ["my-skill"]},
    ]


# ---------------------------------------------------------------------------
# 2. On-demand read: zero upload/copy, catalog authorization, multi-source isolation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_read_skill_uri_reads_all_sources_without_uploading_or_mutating(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    skills_root = tmp_path / "data" / "skills"
    plugins_root = tmp_path / "data" / "plugins"
    workspace_root = tmp_path / "workspaces" / "ws_session"
    sandbox_a_root = tmp_path / "sandbox_a"
    sandbox_b_root = tmp_path / "sandbox_b"

    # Same skill name "pdf" across data, two plugins, workspace, two sandboxes, and remote!
    (skills_root / "pdf").mkdir(parents=True)
    (skills_root / "pdf" / "SKILL.md").write_text(
        "---\ndescription: Data PDF\n---\nDATA_BODY\n", encoding="utf-8"
    )
    (plugins_root / "alice_pdf" / "skills" / "pdf").mkdir(parents=True)
    (plugins_root / "alice_pdf" / "skills" / "pdf" / "SKILL.md").write_text(
        "---\ndescription: Alice PDF\n---\nALICE_BODY\n", encoding="utf-8"
    )
    (plugins_root / "bob_pdf" / "skills" / "pdf").mkdir(parents=True)
    (plugins_root / "bob_pdf" / "skills" / "pdf" / "skill.md").write_text(
        "---\ndescription: Bob PDF\n---\nBOB_BODY\n", encoding="utf-8"
    )
    (workspace_root / "skills" / "pdf").mkdir(parents=True)
    (workspace_root / "skills" / "pdf" / "SKILL.md").write_text(
        "---\ndescription: Workspace PDF\n---\nWORKSPACE_BODY\n", encoding="utf-8"
    )
    sbx_a_skill = sandbox_a_root / "skills" / "pdf" / "SKILL.md"
    sbx_a_skill.parent.mkdir(parents=True)
    sbx_a_skill.write_text(
        "---\ndescription: SbxA PDF\n---\nSBX_A_BODY\n", encoding="utf-8"
    )
    sbx_b_skill = sandbox_b_root / "skills" / "pdf" / "SKILL.md"
    sbx_b_skill.parent.mkdir(parents=True)
    sbx_b_skill.write_text(
        "---\ndescription: SbxB PDF\n---\nSBX_B_BODY\n", encoding="utf-8"
    )

    plugins = [
        StarMetadata(
            name="pdf_ext", author="alice", root_dir_name="alice_pdf", activated=True
        ),
        StarMetadata(
            name="pdf_ext", author="bob", root_dir_name="bob_pdf", activated=True
        ),
    ]
    monkeypatch.setattr(
        skill_manager, "get_astrbot_skills_path", lambda: str(skills_root)
    )
    monkeypatch.setattr(
        skill_manager, "get_astrbot_plugin_path", lambda: str(plugins_root)
    )
    monkeypatch.setattr(
        skill_manager, "get_astrbot_data_path", lambda: str(tmp_path / "data")
    )
    monkeypatch.setattr(star_module, "star_registry", plugins)
    monkeypatch.setattr(agent_capabilities, "star_registry", plugins)

    umo = "webchat:PrivateMessage:alice-session"
    booter_a = _FakeSandboxBooter(sandbox_a_root)
    booter_b = _FakeSandboxBooter(sandbox_b_root)
    sandbox_registry.register(
        umo,
        cast(ComputerBooter, booter_a),
        sandbox_id="sbx-a",
        preset_skills=(
            SandboxPresetSkill.from_scan_item(
                name="pdf", description="SbxA PDF", sandbox_path=sbx_a_skill.as_posix()
            ),
        ),
    )
    sandbox_registry.register(
        umo,
        cast(ComputerBooter, booter_b),
        sandbox_id="sbx-b",
        preset_skills=(
            SandboxPresetSkill.from_scan_item(
                name="pdf", description="SbxB PDF", sandbox_path=sbx_b_skill.as_posix()
            ),
        ),
        set_primary=False,
    )

    remote_resolver = _MemoryRemoteResolver(
        {("pdf", "SKILL.md"): b"---\ndescription: Remote PDF\n---\nREMOTE_BODY\n"}
    )
    remote_skill_resolvers.register("acme-hub", remote_resolver)

    mgr = SkillManager(skills_root=str(skills_root), plugins_root=str(plugins_root))
    listed = mgr.list_skills(runtime="sandbox", include_same_names=True, session_id=umo)
    catalog = await mgr.build_catalog_async(
        skills=listed, workspace_root=workspace_root, include_remote=True
    )
    assert len(catalog) == 7
    assert len({entry.uri for entry in catalog}) == 7

    # Reading data/plugin/workspace/remote URIs must NEVER call get_booter!
    async def _fail_get_booter(*args, **kwargs):
        raise AssertionError("Reading non-sandbox skill URI must not boot a sandbox")

    monkeypatch.setattr(fs_tools, "get_booter", _fail_get_booter)
    monkeypatch.setattr(
        "astrbot.core.skills.skill_resource_io.get_booter", _fail_get_booter
    )

    tool_ctx = _make_tool_context(
        umo=umo, role="member", runtime="sandbox", skill_catalog=catalog
    )
    alice_id = normalize_plugin_uri_id("alice/pdf_ext")
    bob_id = normalize_plugin_uri_id("bob/pdf_ext")
    ws_id = workspace_registry.get_or_register(workspace_root)

    expected_by_uri = {
        "astrbot://skill/data/pdf/SKILL.md": "DATA_BODY",
        f"astrbot://skill/plugin/{alice_id}/pdf/SKILL.md": "ALICE_BODY",
        f"astrbot://skill/plugin/{bob_id}/pdf/SKILL.md": "BOB_BODY",
        f"astrbot://skill/workspace/{ws_id}/pdf/SKILL.md": "WORKSPACE_BODY",
        "astrbot://skill/sandbox/sbx-a/pdf/SKILL.md": "SBX_A_BODY",
        "astrbot://skill/sandbox/sbx-b/pdf/SKILL.md": "SBX_B_BODY",
        "astrbot://skill/remote/acme-hub/pdf/SKILL.md": "REMOTE_BODY",
    }
    assert len(expected_by_uri) == 7
    for uri, marker in expected_by_uri.items():
        if uri.startswith("astrbot://skill/workspace/"):
            # workspace entry is already in catalog because we passed workspace_root
            pass
        result = await fs_tools.FileReadTool().call(tool_ctx, path=uri)
        assert isinstance(result, str)
        assert marker in result, f"Expected {marker} when reading {uri}, got: {result}"

    # Zero uploads or writes happened during reading.
    assert booter_a.uploads == []
    assert booter_b.uploads == []

    # Writing or editing via Skill URI is explicitly forbidden (read-only virtual resources).
    write_err = await fs_tools.FileWriteTool().call(
        tool_ctx,
        path=f"astrbot://skill/plugin/{alice_id}/pdf/SKILL.md",
        content="pwned",
    )
    assert "read-only" in str(write_err).lower()
    edit_err = await fs_tools.FileEditTool().call(
        tool_ctx,
        path=f"astrbot://skill/plugin/{alice_id}/pdf/SKILL.md",
        old="ALICE",
        new="HACKED",
    )
    assert "read-only" in str(edit_err).lower()


@pytest.mark.asyncio
async def test_read_skill_uri_denies_uncataloged_skill_and_symlink_escape(
    tmp_path: Path,
):
    secret_file = tmp_path / "secret.txt"
    secret_file.write_text("TOP_SECRET", encoding="utf-8")

    allowed_dir = tmp_path / "skills" / "allowed-skill"
    allowed_dir.mkdir(parents=True)
    (allowed_dir / "SKILL.md").write_text("Allowed skill", encoding="utf-8")

    hidden_dir = tmp_path / "skills" / "hidden-skill"
    hidden_dir.mkdir(parents=True)
    (hidden_dir / "SKILL.md").write_text("Hidden skill", encoding="utf-8")

    # Catalog ONLY authorizes allowed-skill, not hidden-skill.
    entry = skill_info_to_catalog_entry(
        skill_manager.SkillInfo(
            name="allowed-skill",
            description="Allowed",
            path=str(allowed_dir / "SKILL.md"),
            active=True,
        )
    )
    catalog = SkillCatalog([entry])
    tool_ctx = _make_tool_context(skill_catalog=catalog)

    denied = await fs_tools.FileReadTool().call(
        tool_ctx, path="astrbot://skill/data/hidden-skill/SKILL.md"
    )
    assert "not authorized" in str(denied).lower()
    assert "Hidden skill" not in str(denied)

    # Symlink escape check (skip only when Windows policy denies symlink creation).
    escape_link = allowed_dir / "escape.txt"
    try:
        os.symlink(secret_file, escape_link)
    except OSError:
        pytest.skip("OS policy does not allow creating symlinks in this environment")

    blocked = await fs_tools.FileReadTool().call(
        tool_ctx, path="astrbot://skill/data/allowed-skill/escape.txt"
    )
    assert "TOP_SECRET" not in str(blocked)
    assert "error" in str(blocked).lower()


# ---------------------------------------------------------------------------
# 3. Single-file upload tool: multi-sandbox targeting, zero-copy, cross-sandbox block, auth
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_upload_skill_uri_single_file_non_admin_and_multi_sandbox_isolation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    temp_root = tmp_path / "temp"
    temp_root.mkdir()
    monkeypatch.setattr(
        "astrbot.core.skills.skill_resource_io.get_astrbot_temp_path",
        lambda: str(temp_root),
    )

    plugin_skill_dir = tmp_path / "plugins" / "astrbot" / "skills" / "pdf"
    (plugin_skill_dir / "scripts").mkdir(parents=True)
    (plugin_skill_dir / "SKILL.md").write_text("# PDF Skill\n", encoding="utf-8")
    (plugin_skill_dir / "scripts" / "render.py").write_bytes(b"print('render ok')\n")
    (plugin_skill_dir / "scripts" / "unused.py").write_text(
        "print('do not upload')\n", encoding="utf-8"
    )

    sbx_a_root = tmp_path / "sbx_a"
    sbx_b_root = tmp_path / "sbx_b"
    sbx_a_script = sbx_a_root / "skills" / "browser" / "scripts" / "run.py"
    sbx_a_script.parent.mkdir(parents=True)
    sbx_a_script.write_text("print('sbx-a native')\n", encoding="utf-8")
    sbx_b_root.mkdir(parents=True)

    umo = "telegram:PrivateMessage:member-1"
    other_umo = "telegram:PrivateMessage:other-user-2"
    booter_a = _FakeSandboxBooter(sbx_a_root)
    booter_b = _FakeSandboxBooter(sbx_b_root)
    booter_other = _FakeSandboxBooter(tmp_path / "sbx_other")

    sandbox_registry.register(
        umo,
        cast(ComputerBooter, booter_a),
        sandbox_id="sbx-a",
        preset_skills=(
            SandboxPresetSkill.from_scan_item(
                name="browser",
                description="Native browser",
                sandbox_path=(
                    sbx_a_root / "skills" / "browser" / "SKILL.md"
                ).as_posix(),
            ),
        ),
        set_primary=True,
    )
    sandbox_registry.register(
        umo,
        cast(ComputerBooter, booter_b),
        sandbox_id="sbx-b",
        preset_skills=(),
        set_primary=False,
    )
    sandbox_registry.register(
        other_umo,
        cast(ComputerBooter, booter_other),
        sandbox_id="sbx-other",
        preset_skills=(),
        set_primary=True,
    )

    plugin_entry = skill_info_to_catalog_entry(
        skill_manager.SkillInfo(
            name="pdf",
            description="PDF tools",
            path=str(plugin_skill_dir / "SKILL.md"),
            active=True,
            source_type="plugin",
            plugin_name="astrbot",
            plugin_id="astrbot",
            source_id="astrbot",
            readonly=True,
        )
    )
    sbx_entry = skill_info_to_catalog_entry(
        skill_manager.SkillInfo(
            name="browser",
            description="Native browser",
            path=(sbx_a_root / "skills" / "browser" / "SKILL.md").as_posix(),
            active=True,
            source_type="sandbox_only",
            source_id="sbx-a",
            readonly=True,
        )
    )
    catalog = SkillCatalog([plugin_entry, sbx_entry])

    member_ctx = _make_tool_context(
        umo=umo,
        role="member",
        runtime="sandbox",
        require_admin=True,
        skill_catalog=catalog,
    )

    # 1. Non-admin member CAN upload a single catalog-authorized Skill URI to explicit sbx-b!
    render_uri = "astrbot://skill/plugin/astrbot/pdf/scripts/render.py"
    upload_res = await fs_tools.FileUploadTool().call(
        member_ctx, local_path=render_uri, sandbox_id="sbx-b"
    )
    expected_rel = build_managed_sandbox_skill_path(
        plugin_entry, parse_skill_uri(render_uri)
    )
    assert expected_rel == ".astrbot-skills/plugin/astrbot/pdf/scripts/render.py"
    assert f"/workspace/{expected_rel}" in str(upload_res)
    assert len(booter_b.uploads) == 1
    assert booter_b.uploads[0][0] == expected_rel
    assert booter_b.uploads[0][1] == b"print('render ok')\n"
    # Only the requested single file was uploaded (never sibling files, never sbx-a).
    assert not (
        sbx_b_root / ".astrbot-skills/plugin/astrbot/pdf/scripts/unused.py"
    ).exists()
    assert booter_a.uploads == []

    # 2. Non-admin member is STILL blocked from uploading arbitrary host filesystem paths!
    host_file = tmp_path / "host_secret.txt"
    host_file.write_text("secret", encoding="utf-8")
    host_denied = await fs_tools.FileUploadTool().call(
        member_ctx, local_path=str(host_file), sandbox_id="sbx-b"
    )
    assert "only allowed for admin" in str(host_denied).lower()
    assert len(booter_b.uploads) == 1

    # 3. Non-admin member CANNOT upload a directory URI (single file only).
    dir_denied = await fs_tools.FileUploadTool().call(
        member_ctx,
        local_path="astrbot://skill/plugin/astrbot/pdf/scripts",
        sandbox_id="sbx-b",
    )
    assert "directory" in str(dir_denied).lower()

    # 4. Same-sandbox native URI returns actual path directly with ZERO copy/upload!
    same_sbx_res = await fs_tools.FileUploadTool().call(
        member_ctx,
        local_path="astrbot://skill/sandbox/sbx-a/browser/scripts/run.py",
        sandbox_id="sbx-a",
    )
    assert sbx_a_script.resolve().as_posix() in str(same_sbx_res)
    assert booter_a.uploads == []

    # 5. Cross-sandbox copy (sbx-a -> sbx-b) is explicitly rejected in v1!
    cross_sbx_res = await fs_tools.FileUploadTool().call(
        member_ctx,
        local_path="astrbot://skill/sandbox/sbx-a/browser/scripts/run.py",
        sandbox_id="sbx-b",
    )
    assert "cross-sandbox" in str(cross_sbx_res).lower()
    assert len(booter_b.uploads) == 1

    # 6. Session isolation: member in `umo` CANNOT target `other_umo`'s sandbox!
    other_sbx_denied = await fs_tools.FileUploadTool().call(
        member_ctx, local_path=render_uri, sandbox_id="sbx-other"
    )
    assert "not authorized" in str(other_sbx_denied).lower()
    assert booter_other.uploads == []

    # 7. Admin user keeps ordinary host file upload compatibility!
    admin_ctx = _make_tool_context(
        umo=umo,
        role="admin",
        runtime="sandbox",
        require_admin=True,
        skill_catalog=catalog,
    )
    admin_res = await fs_tools.FileUploadTool().call(
        admin_ctx, local_path=str(host_file), sandbox_id="sbx-b"
    )
    assert "uploaded successfully" in str(admin_res).lower()
    assert booter_b.uploads[-1] == ("host_secret.txt", b"secret")


# ---------------------------------------------------------------------------
# 4. Sandbox lifecycle invalidation after destroy
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_destroyed_sandbox_invalidates_sandbox_uris_and_upload_target(
    tmp_path: Path,
):
    sbx_root = tmp_path / "sbx_ephemeral"
    skill_md = sbx_root / "skills" / "browser" / "SKILL.md"
    skill_md.parent.mkdir(parents=True)
    skill_md.write_text("# Browser Skill\n", encoding="utf-8")

    umo = "webchat:PrivateMessage:lifecycle-test"
    booter = _FakeSandboxBooter(sbx_root)
    inst = computer_client.register_session_sandbox(
        umo,
        cast(ComputerBooter, booter),
        sandbox_id="sbx-temp99",
        preset_skills=(
            SandboxPresetSkill.from_scan_item(
                name="browser", description="Browser", sandbox_path=skill_md.as_posix()
            ),
        ),
        set_primary=True,
    )

    entry = skill_info_to_catalog_entry(
        skill_manager.SkillInfo(
            name="browser",
            description="Browser",
            path=skill_md.as_posix(),
            active=True,
            source_type="sandbox_only",
            source_id=inst.sandbox_id,
            readonly=True,
        )
    )
    tool_ctx = _make_tool_context(
        umo=umo, role="member", runtime="sandbox", skill_catalog=SkillCatalog([entry])
    )

    before = await fs_tools.FileReadTool().call(
        tool_ctx, path="astrbot://skill/sandbox/sbx-temp99/browser/SKILL.md"
    )
    assert "# Browser Skill" in str(before)

    destroyed = await computer_client.destroy_sandbox_instance("sbx-temp99")
    assert destroyed is True
    assert booter.shutdown_called is True

    after_read = await fs_tools.FileReadTool().call(
        tool_ctx, path="astrbot://skill/sandbox/sbx-temp99/browser/SKILL.md"
    )
    assert "destroyed" in str(after_read).lower()

    after_upload = await fs_tools.FileUploadTool().call(
        tool_ctx,
        local_path="astrbot://skill/sandbox/sbx-temp99/browser/SKILL.md",
        sandbox_id="sbx-temp99",
    )
    assert "destroyed" in str(after_upload).lower()


# ---------------------------------------------------------------------------
# 5. Dashboard/API never misclassifies plugin skills via stale sandbox cache (#9754)
# ---------------------------------------------------------------------------


def test_dashboard_does_not_misclassify_plugin_skill_via_stale_sandbox_cache(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    data_dir = tmp_path / "data"
    skills_root = data_dir / "skills"
    plugins_root = data_dir / "plugins"
    skills_root.mkdir(parents=True)
    pdf_dir = plugins_root / "astrbot_pdf" / "skills" / "pdf"
    pdf_dir.mkdir(parents=True)
    (pdf_dir / "SKILL.md").write_text(
        "---\ndescription: Plugin PDF skill\n---\n# PDF\n", encoding="utf-8"
    )

    monkeypatch.setattr(skill_manager, "get_astrbot_data_path", lambda: str(data_dir))
    monkeypatch.setattr(
        skill_manager, "get_astrbot_skills_path", lambda: str(skills_root)
    )
    monkeypatch.setattr(
        skill_manager, "get_astrbot_plugin_path", lambda: str(plugins_root)
    )
    plugin_meta = StarMetadata(
        name="pdf", author="astrbot", root_dir_name="astrbot_pdf", activated=True
    )
    monkeypatch.setattr(star_module, "star_registry", [plugin_meta])

    mgr = SkillManager(skills_root=str(skills_root), plugins_root=str(plugins_root))
    # Plant a stale global sandbox cache claiming "pdf" is in sandbox.
    mgr.set_sandbox_skills_cache(
        [
            {
                "name": "pdf",
                "description": "stale",
                "path": "/workspace/skills/pdf/SKILL.md",
            }
        ]
    )

    assert mgr.is_sandbox_only_skill("pdf") is False

    core_lifecycle = SimpleNamespace(
        astrbot_config={"provider_settings": {"computer_use_runtime": "sandbox"}},
        plugin_manager=SimpleNamespace(
            context=SimpleNamespace(get_all_stars=lambda: [plugin_meta])
        ),
    )
    service = SkillsService(core_lifecycle)
    payload = service.get_skills()
    assert len(payload["skills"]) == 1
    assert payload["skills"][0]["source_type"] == "plugin"
    assert payload["skills"][0]["readonly"] is True
    assert payload["skills"][0]["entry_uri"].startswith("astrbot://skill/plugin/")

    # Dashboard editor can still open and read the plugin skill (read-only) without error!
    file_resp = service.get_skill_file("pdf", "SKILL.md")
    assert "# PDF" in file_resp["content"]
    assert file_resp["editable"] is False


# ---------------------------------------------------------------------------
# 6. Legacy name-based persona selection compatibility & explicit ambiguity handling
# ---------------------------------------------------------------------------


def test_legacy_name_selection_handles_single_and_ambiguous_same_name_skills(
    tmp_path: Path,
):
    data_entry = skill_info_to_catalog_entry(
        skill_manager.SkillInfo(
            name="shared",
            description="Data version",
            path=str(tmp_path / "data" / "shared" / "SKILL.md"),
            active=True,
        )
    )
    plugin_a = skill_info_to_catalog_entry(
        skill_manager.SkillInfo(
            name="shared",
            description="Alice plugin version",
            path=str(tmp_path / "plugins" / "a" / "shared" / "SKILL.md"),
            active=True,
            source_type="plugin",
            plugin_name="alice_pkg",
            plugin_id="alice/pkg",
            readonly=True,
        )
    )
    plugin_b = skill_info_to_catalog_entry(
        skill_manager.SkillInfo(
            name="shared",
            description="Bob plugin version",
            path=str(tmp_path / "plugins" / "b" / "shared" / "SKILL.md"),
            active=True,
            source_type="plugin",
            plugin_name="bob_pkg",
            plugin_id="bob/pkg",
            readonly=True,
        )
    )
    solo = skill_info_to_catalog_entry(
        skill_manager.SkillInfo(
            name="solo",
            description="Unique skill",
            path=str(tmp_path / "data" / "solo" / "SKILL.md"),
            active=True,
        )
    )

    # Unambiguous legacy bare name continues working silently.
    ok_res = resolve_skill_selections(
        [data_entry, plugin_a, solo], allowed_skills=["solo"]
    )
    assert [e.uri for e in ok_res.entries] == [solo.uri]
    assert ok_res.ambiguities == ()

    # Ambiguous legacy bare name chooses deterministically and records explicit diagnostic.
    amb_res = resolve_skill_selections(
        [plugin_b, plugin_a, data_entry], allowed_skills=["shared"]
    )
    assert [e.uri for e in amb_res.entries] == [data_entry.uri]
    assert len(amb_res.ambiguities) == 1
    assert amb_res.ambiguities[0].name == "shared"
    assert set(amb_res.ambiguities[0].candidate_uris) == {
        data_entry.uri,
        plugin_a.uri,
        plugin_b.uri,
    }

    # Strict mode explicitly raises AmbiguousSkillSelectionError with all candidate URIs.
    with pytest.raises(AmbiguousSkillSelectionError) as exc_info:
        resolve_skill_selections(
            [plugin_a, plugin_b], allowed_skills=["shared"], strict_ambiguity=True
        )
    assert set(exc_info.value.candidate_uris) == {plugin_a.uri, plugin_b.uri}

    # Explicit URI selection disambiguates cleanly with zero ambiguity diagnostics.
    uri_res = resolve_skill_selections(
        [data_entry, plugin_a, plugin_b],
        allowed_skills=["shared", plugin_b.uri],
    )
    assert [e.uri for e in uri_res.entries] == [plugin_b.uri]
    assert uri_res.ambiguities == ()


@pytest.mark.asyncio
async def test_remote_resolver_upload_unregistered_rejection_and_read_window(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    temp_root = tmp_path / "temp"
    temp_root.mkdir()
    monkeypatch.setattr(
        "astrbot.core.skills.skill_resource_io.get_astrbot_temp_path",
        lambda: str(temp_root),
    )

    resolver = _MemoryRemoteResolver(
        {
            ("doc-helper", "SKILL.md"): b"line0\nline1\nline2\nline3\n",
            ("doc-helper", "scripts/tool.py"): b"print('remote tool')\n",
        }
    )
    remote_skill_resolvers.register("trusted-hub", resolver)

    umo = "webchat:PrivateMessage:remote-upload-test"
    booter = _FakeSandboxBooter(tmp_path / "sbx_remote")
    sandbox_registry.register(
        umo,
        cast(ComputerBooter, booter),
        sandbox_id="sbx-rem01",
        set_primary=True,
    )

    mgr = SkillManager(
        skills_root=str(tmp_path / "skills"), plugins_root=str(tmp_path / "plugins")
    )
    catalog = await mgr.build_catalog_async(skills=(), include_remote=True)
    ctx = _make_tool_context(
        umo=umo, role="member", runtime="sandbox", skill_catalog=catalog
    )

    # Read with offset/limit slicing on a remote Skill URI (zero uploads)
    sliced = await fs_tools.FileReadTool().call(
        ctx,
        path="astrbot://skill/remote/trusted-hub/doc-helper/SKILL.md",
        offset=1,
        limit=2,
    )
    assert sliced == "line1\nline2\n"
    assert booter.uploads == []

    # Upload single remote script to target sandbox
    up_res = await fs_tools.FileUploadTool().call(
        ctx,
        local_path="astrbot://skill/remote/trusted-hub/doc-helper/scripts/tool.py",
        sandbox_id="sbx-rem01",
    )
    assert ".astrbot-skills/remote/trusted-hub/doc-helper/scripts/tool.py" in str(
        up_res
    )
    assert booter.uploads == [
        (
            ".astrbot-skills/remote/trusted-hub/doc-helper/scripts/tool.py",
            b"print('remote tool')\n",
        )
    ]

    # Once remote provider is unregistered, subsequent reads/uploads fail cleanly (no SSRF fallback).
    remote_skill_resolvers.unregister("trusted-hub")
    revoked = await fs_tools.FileReadTool().call(
        ctx, path="astrbot://skill/remote/trusted-hub/doc-helper/SKILL.md"
    )
    assert "not registered" in str(revoked).lower()

    # Empty catalog (e.g. persona with allowed_skills=[]) strictly blocks all Skill URIs.
    empty_ctx = _make_tool_context(
        umo=umo, role="admin", runtime="sandbox", skill_catalog=SkillCatalog()
    )
    blocked = await fs_tools.FileReadTool().call(
        empty_ctx, path="astrbot://skill/remote/trusted-hub/doc-helper/SKILL.md"
    )
    assert "not authorized" in str(blocked).lower()
