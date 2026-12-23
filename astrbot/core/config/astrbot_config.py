import asyncio
import copy
import enum
import json
import logging
import os
import stat
import tempfile
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path

from filelock import FileLock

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
_MISSING = object()
_WINDOWS_REPLACE_RETRY_DELAYS = (0.005, 0.01, 0.02, 0.05, 0.1)
DASHBOARD_AUTH_FIELD_TYPES: dict[str, type] = {
    "username": str,
    "password": str,
    "pbkdf2_password": str,
    "password_storage_upgraded": bool,
    "password_change_required": bool,
}
DASHBOARD_AUTH_KEYS: tuple[str, ...] = tuple(DASHBOARD_AUTH_FIELD_TYPES)


class DashboardAuthConflictError(RuntimeError):
    """Raised when disk dashboard auth changed after the caller's baseline."""


def resolve_config_target_path(config_path: str | Path) -> Path:
    """Resolve symlinks so atomic writes update the underlying config target."""
    return Path(config_path).resolve()


def replace_config_file(temp_path: Path, target_path: Path) -> None:
    """Atomically replace target_path, retrying transient Windows sharing errors."""
    if os.name != "nt":
        os.replace(temp_path, target_path)
        return

    for delay in _WINDOWS_REPLACE_RETRY_DELAYS:
        try:
            os.replace(temp_path, target_path)
            return
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in {5, 32}:
                raise
            time.sleep(delay)
    os.replace(temp_path, target_path)


@contextmanager
def config_file_lock(
    config_path: str | Path, *, timeout: float = 10.0
) -> Iterator[Path]:
    """Acquire a cross-process lock for a config file and yield its target path."""
    target_path = resolve_config_target_path(config_path)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = target_path.parent / f".{target_path.name}.lock"

    existing_mode: int | None = None
    lock_mode: int | None = None
    if os.name != "nt":
        try:
            existing_mode = stat.S_IMODE(target_path.stat().st_mode)
        except FileNotFoundError:
            existing_mode = None
        lock_mode = (
            ((existing_mode & 0o666) | 0o600) if existing_mode is not None else 0o644
        )
        lock = FileLock(str(lock_path), timeout=timeout, mode=lock_mode)
    else:
        lock = FileLock(str(lock_path), timeout=timeout)

    acquired = False
    try:
        with lock:
            acquired = True
            if os.name != "nt" and lock_mode is not None and existing_mode is not None:
                try:
                    lock_path.chmod(lock_mode)
                except OSError:
                    pass
            yield target_path
    finally:
        if acquired and os.name == "nt":
            with suppress(OSError):
                lock_path.unlink(missing_ok=True)


async def sync_external_dashboard_auth_async(config: object) -> bool:
    """Adopt external dashboard auth changes without blocking the event loop."""
    sync_async = getattr(config, "sync_external_dashboard_auth_changes_async", None)
    if callable(sync_async):
        return bool(await sync_async())
    sync = getattr(config, "sync_external_dashboard_auth_changes", None)
    if callable(sync):
        return bool(await asyncio.to_thread(sync))
    return False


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
        object.__setattr__(self, "_persisted_dashboard_auth", None)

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
        object.__setattr__(
            self,
            "_persisted_dashboard_auth",
            self._extract_dashboard_auth(conf),
        )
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
            permissions = copy.deepcopy(
                default_provider_settings["computer_use_local_permissions"]
            )
            permissions["member"]["allow_execution"] = permissions["member"][
                "filesystem_scope"
            ] != "none" and not provider_settings.get(
                "computer_use_require_admin", True
            )
            permissions["admin"]["filesystem_scope"] = "host"
            provider_settings["computer_use_local_permissions"] = permissions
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

    @staticmethod
    def _extract_dashboard_auth(conf: object) -> dict[str, str | bool] | None:
        if not isinstance(conf, dict):
            return None
        dashboard = conf.get("dashboard")
        if not isinstance(dashboard, dict):
            return None
        return {
            key: dashboard[key]
            for key, expected_type in DASHBOARD_AUTH_FIELD_TYPES.items()
            if key in dashboard and isinstance(dashboard[key], expected_type)
        }

    def _read_disk_dashboard_auth(
        self, target_path: Path | None = None
    ) -> dict[str, str | bool] | None:
        if target_path is not None:
            config_path = target_path
        elif self.config_path:
            config_path = Path(self.config_path)
        else:
            return None
        if not config_path.exists():
            return None
        try:
            with config_path.open(encoding="utf-8-sig") as f:
                conf_str = f.read()
            if conf_str.startswith("\ufeff"):
                conf_str = conf_str[1:]
            disk_conf = json.loads(conf_str)
        except (
            OSError,
            UnicodeDecodeError,
            json.JSONDecodeError,
            RecursionError,
        ) as exc:
            logger.warning(
                "Failed to read existing config for dashboard auth sync (%s); "
                "continuing with in-memory values.",
                type(exc).__name__,
            )
            return None
        return self._extract_dashboard_auth(disk_conf)

    def _clear_password_change_required_flags(self) -> None:
        object.__setattr__(self, "_generated_dashboard_password_change_required", False)
        object.__setattr__(
            self, "_dashboard_password_change_required_from_config", False
        )

    def get_persisted_dashboard_auth(self) -> dict[str, str | bool] | None:
        """Return a copy of the last persisted dashboard auth baseline."""
        with self._save_state_lock:
            return copy.deepcopy(self._persisted_dashboard_auth)

    def _resolve_external_dashboard_auth_for_snapshot(
        self,
        snapshot: dict,
        baseline_auth: dict[str, str | bool] | None,
        original_snapshot_auth: dict[str, str | bool] | None,
        *,
        target_path: Path | None = None,
    ) -> tuple[bool, dict[str, str | bool], set[str]]:
        if baseline_auth is None or original_snapshot_auth is None:
            return False, {}, set()
        dashboard = snapshot.get("dashboard")
        if not isinstance(dashboard, dict):
            return False, {}, set()
        disk_auth = self._read_disk_dashboard_auth(target_path)
        if disk_auth is None:
            return False, {}, set()

        adopted_updates: dict[str, str | bool] = {}
        conflicted_keys: set[str] = set()
        snapshot_changed = False
        for key in DASHBOARD_AUTH_KEYS:
            baseline_val = baseline_auth.get(key, _MISSING)
            orig_val = original_snapshot_auth.get(key, _MISSING)
            if key in disk_auth and disk_auth[key] != baseline_val:
                desired = disk_auth[key]
                adopted_updates[key] = desired
                if orig_val != baseline_val and orig_val != desired:
                    conflicted_keys.add(key)
                if dashboard.get(key, _MISSING) != desired:
                    dashboard[key] = desired
                    snapshot_changed = True
            elif key in original_snapshot_auth:
                desired = original_snapshot_auth[key]
                if dashboard.get(key, _MISSING) != desired:
                    dashboard[key] = desired
                    snapshot_changed = True

        return snapshot_changed, adopted_updates, conflicted_keys

    @staticmethod
    def _compute_external_dashboard_auth_updates(
        candidate_auth: dict[str, str | bool],
        baseline_auth: dict[str, str | bool] | None,
        disk_auth: dict[str, str | bool] | None,
        *,
        eligible_keys: set[str] | None = None,
    ) -> dict[str, str | bool]:
        if baseline_auth is None or disk_auth is None:
            return {}
        updates: dict[str, str | bool] = {}
        for key in DASHBOARD_AUTH_KEYS:
            if eligible_keys is not None and key not in eligible_keys:
                continue
            if key not in disk_auth:
                continue
            disk_val = disk_auth[key]
            baseline_val = baseline_auth.get(key, _MISSING)
            candidate_val = candidate_auth.get(key, _MISSING)
            if eligible_keys is not None:
                if disk_val != baseline_val and disk_val != candidate_val:
                    updates[key] = disk_val
            elif disk_val != baseline_val and candidate_val == baseline_val:
                updates[key] = disk_val
        return updates

    def sync_external_dashboard_auth_changes(self) -> bool:
        """Adopt externally updated dashboard auth fields from disk.

        Returns:
            Whether any in-memory dashboard authentication field was updated.
        """
        with self._save_commit_lock:
            with self._save_state_lock:
                current_auth = self._extract_dashboard_auth(self)
                baseline_auth = copy.deepcopy(self._persisted_dashboard_auth)
            if current_auth is None or baseline_auth is None:
                return False

            disk_auth = self._read_disk_dashboard_auth()
            if disk_auth is None:
                return False

            with self._save_state_lock:
                if self._persisted_dashboard_auth != baseline_auth:
                    return False
                dashboard = self.get("dashboard")
                if not isinstance(dashboard, dict):
                    return False
                current_auth = self._extract_dashboard_auth(self)
                if current_auth is None:
                    return False
                updates = self._compute_external_dashboard_auth_updates(
                    current_auth,
                    baseline_auth,
                    disk_auth,
                )
                if not updates:
                    return False
                dashboard.update(updates)
                persisted = dict(baseline_auth)
                persisted.update(updates)
                object.__setattr__(self, "_persisted_dashboard_auth", persisted)
                if updates.get("password_change_required") is False:
                    self._clear_password_change_required_flags()
                return True

    async def sync_external_dashboard_auth_changes_async(self) -> bool:
        """Adopt externally updated dashboard auth fields without blocking the event loop."""
        return await asyncio.to_thread(self.sync_external_dashboard_auth_changes)

    def commit_dashboard_auth(
        self,
        dashboard_updates: dict[str, object],
        *,
        expected_auth: dict[str, str | bool] | None = None,
        indent: int = 2,
    ) -> None:
        """Atomically commit dashboard auth updates if disk still matches baseline.

        Args:
            dashboard_updates: Dashboard keys and values to apply atomically.
            expected_auth: Baseline auth snapshot captured when the caller started.
            indent: Number of spaces used to indent the JSON output.

        Raises:
            DashboardAuthConflictError: If external disk auth changes occurred
                after the caller's baseline.
        """
        with self._save_commit_lock:
            with config_file_lock(self.config_path) as locked_target_path:
                disk_auth = self._read_disk_dashboard_auth(locked_target_path)
                baseline = (
                    expected_auth
                    if expected_auth is not None
                    else self.get_persisted_dashboard_auth()
                )
                if (
                    disk_auth is not None
                    and baseline is not None
                    and any(
                        key in disk_auth
                        and disk_auth[key] != baseline.get(key, _MISSING)
                        for key in DASHBOARD_AUTH_KEYS
                    )
                ):
                    with self._save_state_lock:
                        dashboard = self.get("dashboard")
                        if isinstance(dashboard, dict):
                            dashboard.update(disk_auth)
                        object.__setattr__(
                            self,
                            "_persisted_dashboard_auth",
                            copy.deepcopy(disk_auth),
                        )
                        if disk_auth.get("password_change_required") is False:
                            self._clear_password_change_required_flags()
                    raise DashboardAuthConflictError(
                        "Dashboard authentication configuration changed externally on disk."
                    )

                with self._save_state_lock:
                    snapshot = copy.deepcopy(dict(self))
                    snapshot_dashboard = snapshot.setdefault("dashboard", {})
                    if not isinstance(snapshot_dashboard, dict):
                        snapshot_dashboard = {}
                        snapshot["dashboard"] = snapshot_dashboard
                    snapshot_dashboard.update(dashboard_updates)
                    revision = self._save_revision + 1
                    object.__setattr__(self, "_save_revision", revision)

                temp_path = self._write_temp_snapshot(
                    locked_target_path, snapshot, indent
                )
                committed = False
                try:
                    replace_config_file(temp_path, locked_target_path)
                    object.__setattr__(self, "_save_committed_revision", revision)
                    committed = True
                    committed_auth = self._extract_dashboard_auth(snapshot)
                    with self._save_state_lock:
                        target_dashboard = self.get("dashboard")
                        if not isinstance(target_dashboard, dict):
                            target_dashboard = {}
                            self["dashboard"] = target_dashboard
                        target_dashboard.update(dashboard_updates)
                        if committed_auth is not None:
                            object.__setattr__(
                                self, "_persisted_dashboard_auth", committed_auth
                            )
                        if dashboard_updates.get("password_change_required") is False:
                            self._clear_password_change_required_flags()
                finally:
                    if not committed:
                        temp_path.unlink(missing_ok=True)

    async def commit_dashboard_auth_async(
        self,
        dashboard_updates: dict[str, object],
        *,
        expected_auth: dict[str, str | bool] | None = None,
        indent: int = 2,
    ) -> None:
        """Atomically commit dashboard auth updates without blocking the event loop."""
        await asyncio.to_thread(
            self.commit_dashboard_auth,
            dashboard_updates,
            expected_auth=expected_auth,
            indent=indent,
        )

    def save_config(
        self, replace_config: dict | None = None, *, indent: int = 2
    ) -> None:
        """Persist the current configuration synchronously.

        Args:
            replace_config: Values to merge into the configuration before saving.
            indent: Number of spaces used to indent the JSON output.
        """
        snapshot, revision, baseline_auth = self._prepare_config_snapshot(
            replace_config
        )
        self._write_config_snapshot(snapshot, revision, indent, baseline_auth)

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
        snapshot, revision, baseline_auth = self._prepare_config_snapshot(
            replace_config
        )
        return await asyncio.to_thread(
            self._write_config_snapshot,
            snapshot,
            revision,
            indent,
            baseline_auth,
        )

    def _prepare_config_snapshot(
        self, replace_config: dict | None
    ) -> tuple[dict, int, dict[str, str | bool] | None]:
        """Create an isolated snapshot and allocate its save revision.

        Args:
            replace_config: Values to merge into the configuration before snapshotting.

        Returns:
            The isolated configuration snapshot, its monotonically increasing
            revision, and the persisted dashboard auth baseline.
        """
        with self._save_state_lock:
            if replace_config:
                self.update(replace_config)
            snapshot = copy.deepcopy(dict(self))
            baseline_auth = (
                copy.deepcopy(self._persisted_dashboard_auth)
                if isinstance(snapshot.get("dashboard"), dict)
                and self._persisted_dashboard_auth is not None
                else None
            )
            revision = self._save_revision + 1
            object.__setattr__(self, "_save_revision", revision)
        return snapshot, revision, baseline_auth

    def _write_temp_snapshot(
        self, target_path: Path, snapshot: dict, indent: int
    ) -> Path:
        fd, temp_name = tempfile.mkstemp(
            dir=target_path.parent,
            prefix=f".{target_path.name}.",
            suffix=".tmp",
        )
        temp_path = Path(temp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8-sig") as f:
                json.dump(snapshot, f, indent=indent, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            if os.name != "nt":
                try:
                    temp_path.chmod(stat.S_IMODE(target_path.stat().st_mode))
                except FileNotFoundError:
                    pass
        except BaseException:
            temp_path.unlink(missing_ok=True)
            raise
        return temp_path

    def _write_config_snapshot(
        self,
        snapshot: dict,
        revision: int,
        indent: int,
        baseline_auth: dict[str, str | bool] | None = None,
    ) -> bool:
        """Write and conditionally commit a prepared configuration snapshot.

        Args:
            snapshot: Isolated configuration data to serialize.
            revision: Revision allocated when the snapshot was prepared.
            indent: Number of spaces used to indent the JSON output.
            baseline_auth: Persisted dashboard auth fields observed when the
                snapshot was prepared.

        Returns:
            Whether the snapshot replaced the current configuration file.
        """
        raw_path = Path(self.config_path)
        target_path = (
            resolve_config_target_path(raw_path)
            if os.name != "nt" or raw_path.is_symlink()
            else Path(os.path.abspath(raw_path))
        )
        # The directory may not exist yet when a config profile is created for
        # the first time (e.g. `create_conf` instantiates AstrBotConfig with a
        # brand-new path). mkstemp would raise FileNotFoundError otherwise.
        target_path.parent.mkdir(parents=True, exist_ok=True)
        original_snapshot_auth = (
            self._extract_dashboard_auth(snapshot)
            if baseline_auth is not None
            else None
        )
        if not self._save_commit_lock.locked():
            self._resolve_external_dashboard_auth_for_snapshot(
                snapshot,
                baseline_auth,
                original_snapshot_auth,
                target_path=target_path,
            )

        temp_path = self._write_temp_snapshot(target_path, snapshot, indent)
        committed = False
        try:
            with self._save_commit_lock:
                if revision > self._save_committed_revision:
                    with config_file_lock(self.config_path) as locked_target_path:
                        (
                            snapshot_changed,
                            adopted_updates,
                            conflicted_keys,
                        ) = self._resolve_external_dashboard_auth_for_snapshot(
                            snapshot,
                            baseline_auth,
                            original_snapshot_auth,
                            target_path=locked_target_path,
                        )
                        if snapshot_changed or locked_target_path != target_path:
                            new_temp_path = self._write_temp_snapshot(
                                locked_target_path, snapshot, indent
                            )
                            temp_path.unlink(missing_ok=True)
                            temp_path = new_temp_path
                        elif os.name != "nt":
                            try:
                                temp_path.chmod(
                                    stat.S_IMODE(locked_target_path.stat().st_mode)
                                )
                            except FileNotFoundError:
                                pass

                        if conflicted_keys:
                            logger.warning(
                                "External dashboard auth change detected on disk "
                                "during save; preserving disk values for conflicting "
                                "fields."
                            )

                        replace_config_file(temp_path, locked_target_path)
                        object.__setattr__(self, "_save_committed_revision", revision)
                        committed = True
                        committed_auth = self._extract_dashboard_auth(snapshot)
                        if committed_auth is not None:
                            with self._save_state_lock:
                                dashboard = self.get("dashboard")
                                if (
                                    adopted_updates
                                    and isinstance(dashboard, dict)
                                    and original_snapshot_auth is not None
                                ):
                                    for key, value in adopted_updates.items():
                                        if dashboard.get(
                                            key, _MISSING
                                        ) == original_snapshot_auth.get(key, _MISSING):
                                            dashboard[key] = value
                                if (
                                    adopted_updates.get("password_change_required")
                                    is False
                                ):
                                    self._clear_password_change_required_flags()
                                object.__setattr__(
                                    self, "_persisted_dashboard_auth", committed_auth
                                )
        finally:
            if not committed:
                temp_path.unlink(missing_ok=True)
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
        return Path(self.config_path).exists()
