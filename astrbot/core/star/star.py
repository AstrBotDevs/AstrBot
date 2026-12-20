from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from types import ModuleType
from typing import TYPE_CHECKING, Literal, NotRequired, TypedDict

from astrbot.core.config import AstrBotConfig

from .runtime.status import PluginActivity

PLUGIN_METADATA_FILENAMES = ("metadata.yaml", "metadata.yml")

star_registry: list[StarMetadata] = []
star_map: dict[str, StarMetadata] = {}
"""key 是模块路径，__module__"""

if TYPE_CHECKING:
    from pathlib import Path

    from packaging.specifiers import SpecifierSet

    from astrbot.core.message.interactive_ui import ViewSpec

    from . import Star


class PluginContributor(TypedDict):
    name: str
    contact: NotRequired[dict[str, str]]


type PluginFunding = dict[str, str | list[str]]


class PluginRuntimeKind(StrEnum):
    """Core runtime responsible for an installation, independent of transport."""

    IN_PROCESS = "in_process"
    SDK = "sdk"


@dataclass
class StarMetadata:
    """插件的元数据。

    当 activated 为 False 时，star_cls 可能为 None，请不要在插件未激活时调用 star_cls 的方法。
    """

    name: str | None = None
    """插件名"""
    author: str | None = None
    """插件作者"""
    desc: str | None = None
    """插件简介"""
    short_desc: str | None = None
    """插件短简介"""
    version: str | None = None
    """插件版本"""
    repo: str | None = None
    """插件仓库地址"""

    star_cls_type: type[Star] | None = None
    """插件的类对象的类型"""
    module_path: str | None = None
    """插件的模块路径"""

    star_cls: Star | None = None
    """插件的类对象"""
    module: ModuleType | None = None
    """插件的模块对象"""
    root_dir_name: str | None = None
    """插件的目录名称"""
    reserved: bool = False
    """是否是 AstrBot 的保留插件"""

    activated: bool = True
    """是否被激活"""

    import_deferred: bool = field(default=False, init=False, repr=False, compare=False)
    """Only the disabled plugin's manifest has been registered."""

    startup_state: Literal["waiting_dependency", "starting"] | None = field(
        default=None, init=False, repr=False, compare=False
    )
    """Pending initialization, including time spent waiting for other plugins."""

    initialized: bool = field(default=False, init=False, repr=False, compare=False)
    """Whether the active plugin instance completed initialization."""

    config: AstrBotConfig | None = None
    """插件配置"""

    star_handler_full_names: list[str] = field(default_factory=list)
    """注册的 Handler 的全名列表"""

    display_name: str | None = None
    """用于展示的插件名称"""

    logo_path: str | None = None
    """插件 Logo 的路径"""

    support_platforms: list[str] = field(default_factory=list)
    """插件声明支持的平台适配器 ID 列表（对应 ADAPTER_NAME_2_TYPE 的 key）"""

    astrbot_version: str | None = None
    """插件要求的 AstrBot 版本范围（PEP 440 specifier，如 >=4.13.0,<4.17.0）"""

    dependencies: dict[str, SpecifierSet] = field(default_factory=dict)
    """Required plugins keyed by normalized author/name."""

    i18n: dict[str, dict] = field(default_factory=dict)
    """插件自带的国际化文案，按 locale 分组。"""

    views: list[ViewSpec] = field(default_factory=list)
    """Declared views, resolved to available entries when the runtime loads."""

    contributors: list[PluginContributor] = field(default_factory=list)
    links: dict[str, str | PluginFunding] = field(default_factory=dict)

    services: list[str] = field(default_factory=list)
    """Service names discovered from stubs or published during initialization."""

    runtime_kind: PluginRuntimeKind = PluginRuntimeKind.IN_PROCESS
    """Runtime selected for this installation, even while it is disabled."""

    _external: bool = field(default=False, repr=False, compare=False)
    """Whether the installation is a remote slot with no local plugin directory."""

    sdk_skill_dirs: dict[str, Path] | None = field(
        default=None, repr=False, compare=False
    )
    """Verified SDK Skill directories, empty if denied or pending. Only local
    installations may use None to discover Skills directly from disk.
    """

    _activity: PluginActivity = field(
        default_factory=PluginActivity, init=False, repr=False, compare=False
    )

    @property
    def plugin_id(self) -> str:
        p_name = (self.name or "unknown").lower().replace("/", "_")
        p_author = (self.author or "unknown").lower().replace("/", "_")
        return f"{p_author}/{p_name}"

    def __str__(self) -> str:
        return f"Plugin {self.name} ({self.version}) by {self.author}: {self.desc}"

    def __repr__(self) -> str:
        return f"Plugin {self.name} ({self.version}) by {self.author}: {self.desc}"
