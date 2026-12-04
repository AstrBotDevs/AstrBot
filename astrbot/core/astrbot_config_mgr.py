import asyncio
import fnmatch
import os
import uuid
from typing import TypedDict, TypeVar

from astrbot.core import AstrBotConfig, logger
from astrbot.core.config.astrbot_config import ASTRBOT_CONFIG_PATH
from astrbot.core.config.default import DEFAULT_CONFIG
from astrbot.core.config.runtime import current_message_config
from astrbot.core.config.snapshot import AstrBotConfigSnapshot
from astrbot.core.config_bindings import BINDING_KEY
from astrbot.core.platform.message_session import MessageSession
from astrbot.core.platform.message_type import MessageType
from astrbot.core.umop_config_router import UmopConfigRouter
from astrbot.core.utils.astrbot_path import get_astrbot_config_path
from astrbot.core.utils.shared_preferences import SharedPreferences

_VT = TypeVar("_VT")


class ConfInfo(TypedDict):
    """Configuration information for a specific session or platform."""

    id: str  # UUID of the configuration or "default"
    name: str
    path: str  # File name to the configuration file


DEFAULT_CONFIG_CONF_INFO = ConfInfo(
    id="default",
    name="default",
    path=ASTRBOT_CONFIG_PATH,
)


class AstrBotConfigManager:
    """A class to manage the system configuration of AstrBot, aka ACM"""

    def __init__(
        self,
        default_config: AstrBotConfig,
        ucr: UmopConfigRouter,
        sp: SharedPreferences,
    ) -> None:
        self.sp = sp
        self.ucr = ucr
        self.confs: dict[str, AstrBotConfig] = {}
        """uuid / "default" -> AstrBotConfig"""
        self.confs["default"] = default_config
        self.abconf_data: dict | None = None
        self._abconf_lock = asyncio.Lock()

    async def initialize(self) -> None:
        """Load configuration profile metadata and profile files."""
        self.abconf_data = await self._load_abconf_mapping()
        self._load_all_configs()

    async def _load_abconf_mapping(self) -> dict:
        """Load configuration profile metadata from persistent storage.

        Returns:
            The persisted mapping, or an empty mapping when no value exists.
        """
        abconf_data = await self.sp.global_get("abconf_mapping", {})
        return abconf_data if abconf_data is not None else {}

    async def _persist_abconf_mapping(self, abconf_data: dict) -> None:
        """Persist configuration profile metadata and refresh memory.

        Args:
            abconf_data: Complete configuration profile metadata mapping.
        """
        await self.sp.global_put("abconf_mapping", abconf_data)
        self.abconf_data = abconf_data

    def _get_abconf_data(self) -> dict:
        """Return configuration profile metadata loaded during initialization.

        Returns:
            The configuration profile metadata mapping.

        Raises:
            RuntimeError: If the manager has not been initialized.
        """
        if self.abconf_data is None:
            raise RuntimeError(
                "AstrBotConfigManager must be initialized before use.",
            )
        return self.abconf_data

    def _load_all_configs(self) -> None:
        """Load all configurations from the shared preferences."""
        abconf_data = self._get_abconf_data()
        self.abconf_data = abconf_data
        for uuid_, meta in abconf_data.items():
            filename = meta["path"]
            conf_path = os.path.join(get_astrbot_config_path(), filename)
            if os.path.exists(conf_path):
                conf = AstrBotConfig(config_path=conf_path)
                self.confs[uuid_] = conf
            else:
                logger.warning(
                    f"Config file {conf_path} for UUID {uuid_} does not exist, skipping.",
                )
                continue

    def _load_conf_mapping(
        self,
        umo: str | MessageSession,
        *,
        follow_route: bool = False,
        binding: dict | None = None,
    ) -> ConfInfo:
        """Resolve one base profile, with explicit session selection taking priority.

        Args:
            umo: Session origin used for exact selection and ordered route matching.
            follow_route: Ignore explicit session selection when previewing routing.
            binding: Optional preloaded session binding to avoid a duplicate read.

        Returns:
            Selected profile metadata, falling back to the default profile.
        """
        # uuid -> { "path": str, "name": str }
        abconf_data = self._get_abconf_data()

        if isinstance(umo, MessageSession):
            umo = str(umo)
        else:
            try:
                umo = str(MessageSession.from_str(umo))  # validate
            except Exception:
                return DEFAULT_CONFIG_CONF_INFO

        if follow_route:
            conf_id = None
        else:
            if binding is None:
                binding = self.sp.get(BINDING_KEY, {}, scope="umo", scope_id=umo) or {}
            conf_id = binding.get("profile_id")
        if not isinstance(conf_id, str) or conf_id not in self.confs:
            conf_id = self.ucr.get_conf_id_for_umop(umo, self.confs)
        if conf_id:
            meta = abconf_data.get(conf_id)
            if meta and isinstance(meta, dict):
                # the bind relation between umo and conf is defined in ucr now, so we remove "umop" here
                meta.pop("umop", None)
                return ConfInfo(**meta, id=conf_id)

        return DEFAULT_CONFIG_CONF_INFO

    async def _save_conf_mapping(
        self,
        abconf_path: str,
        abconf_id: str,
        abconf_name: str | None = None,
    ) -> None:
        """Persist a new configuration profile mapping.

        Args:
            abconf_path: Profile configuration file name.
            abconf_id: Generated profile ID.
            abconf_name: Optional profile display name.
        """
        abconf_data = await self._load_abconf_mapping()
        random_word = abconf_name or uuid.uuid4().hex[:8]
        abconf_data[abconf_id] = {
            "path": abconf_path,
            "name": random_word,
        }
        await self._persist_abconf_mapping(abconf_data)

    def get_conf(self, umo: str | MessageSession | None) -> AstrBotConfig:
        """Read a session's effective configuration or its active message snapshot.

        Args:
            umo: Session origin, or None to read the shared default profile.

        Returns:
            The current message snapshot for a matching session and manager.
            Outside that scope, the routed profile with explicit overrides applied.
        """
        if not umo:
            return self.confs["default"]
        if isinstance(umo, MessageSession):
            umo = f"{umo.platform_id}:{umo.message_type}:{umo.session_id}"

        scope = current_message_config.get()
        if (
            scope is not None
            and scope.active
            and scope.umo == umo
            and scope.context.plugin_manager.context.astrbot_config_mgr is self
        ):
            return scope.config

        self._get_abconf_data()
        binding = self.sp.get(BINDING_KEY, {}, scope="umo", scope_id=umo) or {}
        conf_id = self._load_conf_mapping(umo, binding=binding)["id"]
        conf = self.confs.get(conf_id) or self.confs["default"]
        overrides = binding.get("overrides", {})
        if overrides:
            return AstrBotConfigSnapshot(conf, overrides)
        return conf

    async def get_platform_configs(
        self, platform_id: str, message_types: tuple[MessageType, ...]
    ) -> list[AstrBotConfig]:
        """Collect possible profiles for bot-wide command registration.

        Args:
            platform_id: Adapter instance ID, not the platform type.
            message_types: Message types supported by the registered commands.

        Returns:
            A conservative union of profiles matching the adapter. Ordered
            catch-all routes and shadowed literal or identical session patterns
            are respected. Overlapping complex globs can overestimate this union;
            per-session message dispatch remains the authorization boundary.
        """
        profiles: dict[str, AstrBotConfig] = {}
        metadata = self._get_abconf_data()
        configs: list[AstrBotConfig] = []
        for message_type in message_types:
            seen_patterns: set[str] = set()
            for pattern, conf_id in self.ucr.umop_to_conf_id.items():
                parts = self.ucr._split_umo(pattern)
                if parts is None:
                    continue
                platform_pattern, type_pattern, session_pattern = parts
                if not fnmatch.fnmatchcase(platform_id, platform_pattern or "*"):
                    continue
                if not fnmatch.fnmatchcase(message_type.value, type_pattern or "*"):
                    continue
                session_pattern = session_pattern or "*"
                if session_pattern in seen_patterns:
                    continue
                if not any(char in session_pattern for char in "*?[") and any(
                    fnmatch.fnmatchcase(session_pattern, previous)
                    for previous in seen_patterns
                ):
                    continue
                seen_patterns.add(session_pattern)
                meta = metadata.get(conf_id)
                config = self.confs.get(conf_id)
                if not (meta and isinstance(meta, dict) and config):
                    conf_id, config = "default", self.default_conf
                profiles[conf_id] = config
                if not session_pattern.strip("*"):
                    break
            else:
                # Without a session catch-all, unmatched sessions still use
                # the default profile, even when some sessions are routed.
                profiles["default"] = self.default_conf
        configs.extend(profiles.values())
        configs.extend(
            await self._binding_configs(platform_id, message_types, metadata)
        )
        return configs

    async def _binding_configs(
        self,
        platform_id: str,
        message_types: tuple[MessageType, ...],
        metadata: dict,
    ) -> list[AstrBotConfig]:
        """Collect effective profiles selected by exact session bindings.

        Args:
            platform_id: Adapter instance ID, not the platform type.
            message_types: Message types supported by the registered commands.
            metadata: Loaded profile metadata keyed by profile ID.

        Returns:
            One effective configuration per binding that outranks routing for a
            session of this adapter, with its session overrides applied.
        """
        configs: list[AstrBotConfig] = []
        for umo, binding in (await self._session_bindings()).items():
            parts = self.ucr._split_umo(umo)
            if parts is None:
                continue
            platform_pattern, type_pattern, _session_pattern = parts
            if not fnmatch.fnmatchcase(platform_id, platform_pattern or "*"):
                continue
            if not any(
                fnmatch.fnmatchcase(message_type.value, type_pattern or "*")
                for message_type in message_types
            ):
                continue
            conf_id = binding.get("profile_id") or self.ucr.get_conf_id_for_umop(umo)
            meta = metadata.get(conf_id)
            config = self.confs.get(conf_id)
            if not (meta and isinstance(meta, dict) and config):
                config = self.default_conf
            overrides = binding.get("overrides") or {}
            configs.append(
                AstrBotConfigSnapshot(config, overrides) if overrides else config
            )
        return configs

    async def _session_bindings(self) -> dict[str, dict]:
        """Read exact session bindings used by the dashboard and overrides.

        Returns:
            Binding UMO patterns mapped to their stored binding data. An empty
            mapping means the backend cannot list them, so route matching alone
            decides which profiles may serve the adapter.
        """
        try:
            records = await self.sp.range_get_async("umo", key=BINDING_KEY)
        except Exception as exc:
            logger.warning(f"Failed to read session bindings: {exc}")
            return {}
        if not isinstance(records, (list, tuple)):
            return {}
        bindings: dict[str, dict] = {}
        for record in records:
            value = getattr(record, "value", None)
            binding = value.get("val") if isinstance(value, dict) else None
            if isinstance(binding, dict):
                bindings[record.scope_id] = binding
        return bindings

    def _create_message_config(
        self, umo: str
    ) -> tuple[AstrBotConfigSnapshot, frozenset[str]]:
        """Create an independent configuration for a new pipeline execution.

        Args:
            umo: Final session origin of the incoming message.

        Returns:
            A fresh runtime configuration and its explicit override paths.
        """
        self._get_abconf_data()
        binding = self.sp.get(BINDING_KEY, {}, scope="umo", scope_id=umo) or {}
        conf_id = self._load_conf_mapping(umo, binding=binding)["id"]
        conf = self.confs.get(conf_id) or self.confs["default"]
        overrides = binding.get("overrides", {})
        return AstrBotConfigSnapshot(conf, overrides), frozenset(overrides)

    @property
    def default_conf(self) -> AstrBotConfig:
        """获取默认配置文件"""
        return self.confs["default"]

    def get_conf_info(
        self, umo: str | MessageSession, *, follow_route: bool = False
    ) -> ConfInfo:
        """Return the metadata of the session's selected base profile.

        Args:
            umo: Exact session origin.
            follow_route: Preview the routing result without the explicit selection.

        Returns:
            Metadata of the selected base profile.
        """
        if isinstance(umo, MessageSession):
            umo = f"{umo.platform_id}:{umo.message_type}:{umo.session_id}"

        return self._load_conf_mapping(umo, follow_route=follow_route)

    def get_conf_list(self) -> list[ConfInfo]:
        """获取所有配置文件的元数据列表"""
        conf_list = []
        abconf_mapping = self._get_abconf_data()
        for uuid_, meta in abconf_mapping.items():
            if not isinstance(meta, dict):
                continue
            meta.pop("umop", None)
            conf_list.append(ConfInfo(**meta, id=uuid_))
        conf_list.append(DEFAULT_CONFIG_CONF_INFO)
        return conf_list

    async def create_conf(
        self,
        config: dict = DEFAULT_CONFIG,
        name: str | None = None,
    ) -> str:
        """Create and persist a configuration profile.

        Args:
            config: Initial profile configuration.
            name: Optional display name.

        Returns:
            The generated configuration profile ID.
        """
        async with self._abconf_lock:
            conf_uuid = str(uuid.uuid4())
            conf_file_name = f"abconf_{conf_uuid}.json"
            conf_path = os.path.join(get_astrbot_config_path(), conf_file_name)
            conf = AstrBotConfig(config_path=conf_path, default_config=config)
            conf.save_config()
            await self._save_conf_mapping(
                conf_file_name,
                conf_uuid,
                abconf_name=name,
            )
            self.confs[conf_uuid] = conf
            return conf_uuid

    async def delete_conf(self, conf_id: str) -> bool:
        """Delete a configuration profile.

        Args:
            conf_id: Configuration profile ID.

        Returns:
            Whether the profile was deleted.

        Raises:
            ValueError: If the default profile is requested.
        """
        if conf_id == "default":
            raise ValueError("不能删除默认配置文件")

        async with self._abconf_lock:
            # 从映射中移除
            abconf_data = await self._load_abconf_mapping()
            if conf_id not in abconf_data:
                logger.warning(f"配置文件 {conf_id} 不存在于映射中")
                return False

            # 获取配置文件路径
            conf_path = os.path.join(
                get_astrbot_config_path(),
                abconf_data[conf_id]["path"],
            )

            # 删除配置文件
            try:
                if os.path.exists(conf_path):
                    os.remove(conf_path)
                    logger.info(f"已删除配置文件: {conf_path}")
            except Exception as e:
                logger.error(f"删除配置文件 {conf_path} 失败: {e}")
                return False

            # 从内存中移除
            if conf_id in self.confs:
                del self.confs[conf_id]

            # 从映射中移除
            del abconf_data[conf_id]
            await self._persist_abconf_mapping(abconf_data)

            logger.info(f"成功删除配置文件 {conf_id}")
            return True

    async def update_conf_info(
        self,
        conf_id: str,
        name: str | None = None,
    ) -> bool:
        """Update configuration profile metadata.

        Args:
            conf_id: Configuration profile ID.
            name: Optional new display name.

        Returns:
            Whether the profile metadata was updated.
        """
        if conf_id == "default":
            raise ValueError("不能更新默认配置文件的信息")

        async with self._abconf_lock:
            abconf_data = await self._load_abconf_mapping()
            if conf_id not in abconf_data:
                logger.warning(f"配置文件 {conf_id} 不存在于映射中")
                return False

            # 更新名称
            if name is not None:
                abconf_data[conf_id]["name"] = name

            # 保存更新
            await self._persist_abconf_mapping(abconf_data)
            logger.info(f"成功更新配置文件 {conf_id} 的信息")
            return True

    def g(
        self,
        umo: str | None = None,
        key: str | None = None,
        default: _VT = None,
    ) -> _VT:
        """获取配置项。umo 为 None 时使用默认配置"""
        if umo is None:
            return self.confs["default"].get(key, default)
        conf = self.get_conf(umo)
        return conf.get(key, default)
