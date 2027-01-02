import asyncio
import copy
import enum
import json
import logging
import os
import tempfile
import threading
from pathlib import Path

from astrbot.core.utils.astrbot_path import get_astrbot_data_path
from astrbot.core.utils.auth_password import (
    generate_dashboard_password,
    hash_dashboard_password,
    hash_md5_dashboard_password,
    validate_dashboard_password,
)
from astrbot.core.utils.migra_helper import migrate_config_on_load

from .default import DEFAULT_CONFIG, DEFAULT_VALUE_MAP

DASHBOARD_INITIAL_PASSWORD_ENV = "ASTRBOT_DASHBOARD_INITIAL_PASSWORD"
logger = logging.getLogger("astrbot")


class RateLimitStrategy(enum.Enum):
    STALL = "stall"
    DISCARD = "discard"


class AstrBotConfig(dict):
    """从配置文件中加载的配置，支持直接通过点号操作符访问根配置项。

    - 初始化时会将传入的 default_config 与配置文件进行比对，如果配置文件中缺少配置项则会自动插入默认值并进行一次写入操作。会递归检查配置项。
    - 如果配置文件路径对应的文件不存在，则会自动创建并写入默认配置。
    - 如果传入了 schema，将会通过 schema 解析出 default_config，此时传入的 default_config 会被忽略。
    """

    config_path: str
    default_config: dict
    schema: dict | None
    _generated_dashboard_password: str | None = None

    def __init__(
        self,
        config_path: str | None = None,
        default_config: dict = DEFAULT_CONFIG,
        schema: dict | None = None,
    ) -> None:
        super().__init__()

        if config_path is None:
            config_path = str(Path(get_astrbot_data_path()) / "cmd_config.json")

        # 调用父类的 __setattr__ 方法，防止保存配置时将此属性写入配置文件
        object.__setattr__(self, "config_path", config_path)
        object.__setattr__(self, "default_config", default_config)
        object.__setattr__(self, "schema", schema)
        object.__setattr__(self, "_save_state_lock", threading.Lock())
        object.__setattr__(self, "_save_commit_lock", threading.Lock())
        object.__setattr__(self, "_save_revision", 0)
        object.__setattr__(self, "_save_committed_revision", 0)

        # An empty schema ({}) is falsy but valid: zero config items, not the global defaults.
        if schema is not None:
            default_config = self._config_schema_to_default_config(schema)

        if not self.check_exist():
            """不存在时载入默认配置"""
            self.update(copy.deepcopy(default_config))
            if default_config is DEFAULT_CONFIG:
                self["dashboard"]["onboarding_pending"] = True
            self.save_config(indent=4)
            object.__setattr__(self, "first_deploy", True)  # 标记第一次部署

        with open(config_path, encoding="utf-8-sig") as f:
            conf_str = f.read()
            # Handle UTF-8 BOM if present
            if conf_str.startswith("\ufeff"):
                conf_str = conf_str[1:]
            conf = json.loads(conf_str)
        dashboard_conf = conf.get("dashboard")
        stored_dashboard_password_change_required = bool(
            isinstance(dashboard_conf, dict)
            and dashboard_conf.get("password_change_required", False)
        )
        if stored_dashboard_password_change_required:
            object.__setattr__(
                self,
                "_dashboard_password_change_required_from_config",
                True,
            )
        config_migrated = False
        if default_config is DEFAULT_CONFIG:
            config_migrated = migrate_config_on_load(conf, Path(config_path))
        provider_settings = conf.get("provider_settings")
        default_provider_settings = default_config.get("provider_settings")
        if (
            isinstance(provider_settings, dict)
            and isinstance(default_provider_settings, dict)
            and "computer_use_local_permissions" in default_provider_settings
            and "computer_use_local_permissions" not in provider_settings
        ):
            # Preserve legacy execution grants when migrating to role policies.
            from .default import get_local_permission_defaults

            permissions = get_local_permission_defaults()
            permissions["member"]["allow_execution"] = permissions["member"][
                "filesystem_scope"
            ] != "none" and not provider_settings.get(
                "computer_use_require_admin", True
            )
            permissions["admin"]["filesystem_scope"] = "host"
            provider_settings["computer_use_local_permissions"] = permissions
            config_migrated = True
        if default_config is DEFAULT_CONFIG and isinstance(provider_settings, dict):
            permissions = provider_settings.get("computer_use_local_permissions", {})
            if isinstance(permissions, dict):
                for role in ("admin", "member"):
                    policy = permissions.setdefault(role, {})
                    if not isinstance(policy, dict):
                        continue
                    if "workspace_access" not in policy:
                        local = provider_settings.get("computer_use_runtime") == "local"
                        enabled = local and policy.get(
                            "filesystem_scope", "workspace"
                        ) in ("host", "workspace")
                        policy["workspace_access"] = "read_write" if enabled else "off"
                        if enabled and role == "admin":
                            policy.setdefault("allow_execution", True)
                            policy.setdefault("allow_network", True)
                        config_migrated = True
                    if policy.get("workspace_access") != "read_write":
                        for key in (
                            "allow_execution",
                            "allow_network",
                            "allow_sandbox_execution",
                        ):
                            if policy.get(key):
                                policy[key] = False
                                config_migrated = True
        # 检查配置完整性，并插入
        has_new = self.check_config_integrity(default_config, conf, schema=schema)
        has_new |= config_migrated
        self.update(conf)
        dashboard = self.get("dashboard")
        if (
            isinstance(dashboard, dict)
            and not dashboard.get("pbkdf2_password")
            and not dashboard.get("password")
        ):
            self.reset_dashboard_password()
        elif has_new:
            self.save_config()

    def reset_dashboard_password(self) -> None:
        """Generate and persist a temporary WebUI password for this startup.

        Reuse a password already generated while loading an empty configuration
        so the startup banner shows the same password that was saved.
        """
        if self._generated_dashboard_password is not None:
            return
        generated_password = self._resolve_initial_dashboard_password()
        dashboard = self["dashboard"]
        dashboard["pbkdf2_password"] = hash_dashboard_password(generated_password)
        dashboard["password"] = hash_md5_dashboard_password(generated_password)
        dashboard["password_storage_upgraded"] = True
        dashboard["password_change_required"] = True
        self.save_config()
        object.__setattr__(
            self,
            "_generated_dashboard_password",
            generated_password,
        )
        object.__setattr__(
            self,
            "_generated_dashboard_password_change_required",
            True,
        )

    @staticmethod
    def _resolve_initial_dashboard_password() -> str:
        env_password = os.environ.get(DASHBOARD_INITIAL_PASSWORD_ENV)
        if env_password is None:
            return generate_dashboard_password()
        validate_dashboard_password(env_password)
        return env_password

    def _config_schema_to_default_config(self, schema: dict) -> dict:
        """将 Schema 转换成 Config"""
        conf = {}

        def _parse_schema(schema: dict, conf: dict) -> None:
            for k, v in schema.items():
                if v["type"] not in DEFAULT_VALUE_MAP:
                    raise TypeError(
                        f"不受支持的配置类型 {v['type']}。支持的类型有：{DEFAULT_VALUE_MAP.keys()}",
                    )
                if "default" in v:
                    default = v["default"]
                else:
                    default = DEFAULT_VALUE_MAP[v["type"]]

                if v["type"] == "object":
                    conf[k] = {}
                    _parse_schema(v["items"], conf[k])
                elif v["type"] == "template_list":
                    conf[k] = default
                else:
                    conf[k] = default

        _parse_schema(schema, conf)

        return conf

    def check_config_integrity(
        self, refer_conf: dict, conf: dict, path="", schema: dict | None = None
    ):
        """Check the integrity of a user config against its reference defaults.

        Args:
            refer_conf: Reference configuration holding default values.
            conf: User configuration, checked and normalized in place.
            path: Dot-separated path of the current level, used for logging.
            schema: Schema nodes parallel to ``refer_conf`` at this level. Entries
                declared as ``"type": "dict"`` are free-form mappings, so their
                user-added keys are preserved instead of being treated as stale.

        Returns:
            True if any items were added or the key order was fixed.
        """
        has_new = False

        # 创建一个新的有序字典以保持参考配置的顺序
        new_conf = {}

        # 先按照参考配置的顺序添加配置项
        for key, value in refer_conf.items():
            child_schema = schema.get(key) if schema else None
            if key not in conf:
                # 配置项不存在，插入默认值
                path_ = path + "." + key if path else key
                logger.info("Config key missing; added default.")
                new_conf[key] = copy.deepcopy(value)
                has_new = True
            elif conf[key] is None:
                # 配置项为 None，使用默认值
                new_conf[key] = copy.deepcopy(value)
                has_new = True
            elif isinstance(value, dict):
                # 递归检查子配置项
                if not isinstance(conf[key], dict):
                    # 类型不匹配，使用默认值
                    new_conf[key] = copy.deepcopy(value)
                    has_new = True
                elif (
                    isinstance(child_schema, dict)
                    and child_schema.get("type") == "dict"
                ):
                    # Free-form mapping declared as "type": "dict": user-added
                    # keys are data instead of stale entries, keep them as-is.
                    new_conf[key] = conf[key]
                elif (path + "." + key if path else key) == "agent.config":
                    # Runner config is normalized according to runner_type when saved.
                    new_conf[key] = conf[key]
                else:
                    # 递归检查并同步顺序
                    child_items = (
                        child_schema.get("items")
                        if isinstance(child_schema, dict)
                        else None
                    )
                    child_has_new = self.check_config_integrity(
                        value,
                        conf[key],
                        path + "." + key if path else key,
                        schema=child_items if isinstance(child_items, dict) else None,
                    )
                    new_conf[key] = conf[key]
                    has_new |= child_has_new
            else:
                # 直接使用现有配置
                new_conf[key] = conf[key]

        # 检查是否存在参考配置中没有的配置项
        for key in list(conf.keys()):
            if key not in refer_conf:
                path_ = path + "." + key if path else key
                logger.info("Config key removed: %s", path_)
                has_new = True

        # 顺序不一致也算作变更
        if list(conf.keys()) != list(new_conf.keys()):
            if path:
                logger.info("Config key order fixed: %s", path)
            else:
                logger.info("Config key order fixed")
            has_new = True

        # 更新原始配置
        conf.clear()
        conf.update(new_conf)

        return has_new

    def save_config(
        self, replace_config: dict | None = None, *, indent: int = 2
    ) -> None:
        """Persist the current configuration synchronously.

        Args:
            replace_config: Values to merge into the configuration before saving.
            indent: Number of spaces used to indent the JSON output.
        """
        snapshot, revision = self._prepare_config_snapshot(replace_config)
        self._write_config_snapshot(snapshot, revision, indent)

    async def save_config_async(
        self, replace_config: dict | None = None, *, indent: int = 2
    ) -> bool:
        """Persist a stable configuration snapshot without blocking the event loop.

        Args:
            replace_config: Values to merge into the configuration before saving.
            indent: Number of spaces used to indent the JSON output.

        Returns:
            Whether this snapshot was committed. A newer committed snapshot supersedes
            an older snapshot.
        """
        snapshot, revision = self._prepare_config_snapshot(replace_config)
        return await asyncio.to_thread(
            self._write_config_snapshot,
            snapshot,
            revision,
            indent,
        )

    def _prepare_config_snapshot(self, replace_config: dict | None) -> tuple[dict, int]:
        """Create an isolated snapshot and allocate its save revision.

        Args:
            replace_config: Values to merge into the configuration before snapshotting.

        Returns:
            The isolated configuration snapshot and its monotonically increasing
            revision.
        """
        with self._save_state_lock:
            if replace_config:
                self.update(replace_config)
            snapshot = copy.deepcopy(dict(self))
            revision = self._save_revision + 1
            object.__setattr__(self, "_save_revision", revision)
        return snapshot, revision

    def _write_config_snapshot(
        self, snapshot: dict, revision: int, indent: int
    ) -> bool:
        """Write and conditionally commit a prepared configuration snapshot.

        Args:
            snapshot: Isolated configuration data to serialize.
            revision: Revision allocated when the snapshot was prepared.
            indent: Number of spaces used to indent the JSON output.

        Returns:
            Whether the snapshot replaced the current configuration file.
        """
        directory = os.path.dirname(os.path.abspath(self.config_path)) or "."
        # The directory may not exist yet when a config profile is created for
        # the first time (e.g. `create_conf` instantiates AstrBotConfig with a
        # brand-new path). mkstemp would raise FileNotFoundError otherwise.
        os.makedirs(directory, exist_ok=True)
        fd, temp_path = tempfile.mkstemp(
            dir=directory,
            prefix=f".{os.path.basename(self.config_path)}.",
            suffix=".tmp",
        )
        committed = False
        try:
            with os.fdopen(fd, "w", encoding="utf-8-sig") as f:
                json.dump(snapshot, f, indent=indent, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            with self._save_commit_lock:
                if revision > self._save_committed_revision:
                    os.replace(temp_path, self.config_path)
                    object.__setattr__(
                        self,
                        "_save_committed_revision",
                        revision,
                    )
                    committed = True
        finally:
            if not committed:
                try:
                    os.unlink(temp_path)
                except FileNotFoundError:
                    pass
        return committed

    def __getattr__(self, item):
        try:
            return self[item]
        except KeyError:
            return None

    def __delattr__(self, key) -> None:
        try:
            del self[key]
            self.save_config()
        except KeyError:
            raise AttributeError(f"没有找到 Key: '{key}'")

    def __setattr__(self, key, value) -> None:
        self[key] = value

    def check_exist(self) -> bool:
        if not self.config_path:  # 加判空
            return False
        return os.path.exists(self.config_path)
