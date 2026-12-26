"""Tests for config module."""

import asyncio
import copy
import json
import os
import threading
from pathlib import Path

import pytest

from astrbot.core.config.astrbot_config import AstrBotConfig
from astrbot.core.config.default import (
    DEFAULT_CONFIG,
    DEFAULT_VALUE_MAP,
    get_local_permission_defaults,
)
from astrbot.core.config.i18n_utils import ConfigMetadataI18n
from astrbot.core.utils.auth_password import (
    DEFAULT_DASHBOARD_PASSWORD,
    hash_dashboard_password,
    hash_md5_dashboard_password,
    validate_dashboard_password,
    verify_dashboard_password,
)


@pytest.fixture
def temp_config_path(tmp_path):
    """Create a temporary config path."""
    return str(tmp_path / "test_config.json")


@pytest.fixture
def minimal_default_config():
    """Create a minimal default config for testing."""
    return {
        "config_version": 2,
        "platform_settings": {
            "unique_session": False,
            "rate_limit": {
                "time": 60,
                "count": 30,
                "strategy": "stall",
            },
        },
        "provider_settings": {
            "enable": True,
            "default_provider_id": "",
        },
    }


class TestAstrBotConfigLoad:
    """Tests for AstrBotConfig loading and initialization."""

    def test_init_creates_file_if_not_exists(
        self, temp_config_path, minimal_default_config
    ):
        """Test that config file is created when it doesn't exist."""
        assert not os.path.exists(temp_config_path)

        config = AstrBotConfig(
            config_path=temp_config_path, default_config=minimal_default_config
        )

        assert os.path.exists(temp_config_path)
        assert config.config_version == 2
        assert config.platform_settings["unique_session"] is False

    def test_init_loads_existing_file(self, temp_config_path, minimal_default_config):
        """Test that existing config file is loaded."""
        existing_config = {
            "config_version": 2,
            "platform_settings": {"unique_session": True},
            "provider_settings": {"enable": False},
        }
        with open(temp_config_path, "w", encoding="utf-8-sig") as f:
            json.dump(existing_config, f)

        config = AstrBotConfig(
            config_path=temp_config_path, default_config=minimal_default_config
        )

        assert config.platform_settings["unique_session"] is True
        assert config.provider_settings["enable"] is False

    @pytest.mark.parametrize("require_admin", [True, False])
    @pytest.mark.parametrize("system", ["Windows", "Linux", "Darwin"])
    def test_migrates_legacy_local_computer_permissions(
        self,
        temp_config_path,
        require_admin,
        system,
    ):
        """Legacy admin switches should become explicit Local role policies."""
        default_config = {
            "provider_settings": {
                "computer_use_require_admin": True,
                "computer_use_local_permissions": get_local_permission_defaults(system),
            }
        }
        with open(temp_config_path, "w", encoding="utf-8-sig") as file:
            json.dump(
                {
                    "provider_settings": {
                        "computer_use_require_admin": require_admin,
                    }
                },
                file,
            )

        config = AstrBotConfig(
            config_path=temp_config_path,
            default_config=default_config,
        )

        permissions = config["provider_settings"]["computer_use_local_permissions"]
        assert permissions["member"] == {
            "allow_execution": not require_admin,
            "allow_network": False,
            "filesystem_scope": "workspace",
        }
        assert permissions["admin"] == {
            "allow_execution": True,
            "allow_network": True,
            "filesystem_scope": "host",
        }
        assert (
            json.loads(Path(temp_config_path).read_text(encoding="utf-8-sig"))[
                "provider_settings"
            ]["computer_use_local_permissions"]
            == permissions
        )

    @pytest.mark.parametrize("system", ["Windows", "Linux", "Darwin"])
    @pytest.mark.parametrize("scope", [None, "none", "workspace", "host"])
    def test_local_defaults_preserve_existing_policies(
        self, temp_config_path, system, scope
    ):
        defaults = get_local_permission_defaults(system)
        existing = {"member": {"filesystem_scope": scope}} if scope else {}
        if scope:
            Path(temp_config_path).write_text(
                json.dumps(
                    {"provider_settings": {"computer_use_local_permissions": existing}}
                )
            )
        config = AstrBotConfig(
            temp_config_path,
            default_config={
                "provider_settings": {"computer_use_local_permissions": defaults}
            },
        )
        expected = {
            role: {**policy, **existing.get(role, {})}
            for role, policy in defaults.items()
        }
        assert config["provider_settings"]["computer_use_local_permissions"] == expected
        assert (
            json.loads(Path(temp_config_path).read_text(encoding="utf-8-sig"))[
                "provider_settings"
            ]["computer_use_local_permissions"]
            == expected
        )
        assert defaults == get_local_permission_defaults(system)

    @pytest.mark.parametrize("system", ["Windows", "Linux", "Darwin"])
    @pytest.mark.parametrize("config_version", [4, 5, 6])
    @pytest.mark.parametrize("is_profile", [False, True])
    def test_windows_member_workspace_upgrade_is_persisted_once(
        self, tmp_path, monkeypatch, system, config_version, is_profile
    ):
        """Migrate the old Windows default once in global and profile configs."""
        profile_root = tmp_path / "profiles"
        profile_root.mkdir()
        monkeypatch.setattr(
            "astrbot.core.utils.migra_helper.get_astrbot_config_path",
            lambda: str(profile_root),
        )
        monkeypatch.setattr(
            "astrbot.core.utils.migra_helper.get_astrbot_data_path",
            lambda: str(tmp_path),
        )
        monkeypatch.setattr(
            "astrbot.core.utils.migra_helper.platform.system", lambda: system
        )
        default_path = tmp_path / "cmd_config.json"
        default_path.write_text(json.dumps(DEFAULT_CONFIG), encoding="utf-8")
        config_path = profile_root / "custom.json" if is_profile else default_path
        config = copy.deepcopy(DEFAULT_CONFIG)
        config["config_version"] = config_version
        permissions = config["provider_settings"]["computer_use_local_permissions"]
        disabled = {
            "allow_execution": False,
            "allow_network": False,
            "filesystem_scope": "none",
        }
        permissions["member"] = disabled.copy()
        permissions["admin"] = disabled.copy()
        config_path.write_text(json.dumps(config), encoding="utf-8")

        loaded = AstrBotConfig(config_path=str(config_path))

        expected = {
            **disabled,
            "filesystem_scope": (
                "workspace" if system == "Windows" and config_version < 5 else "none"
            ),
        }
        persisted = json.loads(config_path.read_text(encoding="utf-8-sig"))
        assert persisted["config_version"] == max(
            config_version, DEFAULT_CONFIG["config_version"]
        )
        assert persisted["provider_settings"]["computer_use_local_permissions"] == {
            "member": expected,
            "admin": disabled,
        }

        loaded["provider_settings"]["computer_use_local_permissions"]["member"] = (
            disabled.copy()
        )
        loaded.save_config()
        reloaded = AstrBotConfig(config_path=str(config_path))
        assert reloaded["provider_settings"]["computer_use_local_permissions"] == {
            "member": disabled,
            "admin": disabled,
        }

    @pytest.mark.parametrize(
        "member",
        [
            {
                "allow_execution": False,
                "allow_network": False,
                "filesystem_scope": "workspace",
            },
            {
                "allow_execution": False,
                "allow_network": False,
                "filesystem_scope": "host",
            },
            {
                "allow_execution": True,
                "allow_network": False,
                "filesystem_scope": "workspace",
            },
            {
                "allow_execution": True,
                "allow_network": True,
                "filesystem_scope": "host",
            },
        ],
    )
    def test_windows_workspace_upgrade_preserves_other_member_policies(
        self, tmp_path, monkeypatch, member
    ):
        """Keep customized Windows execution and file grants unchanged."""
        monkeypatch.setattr(
            "astrbot.core.utils.migra_helper.platform.system", lambda: "Windows"
        )
        config_path = tmp_path / "custom.json"
        config = copy.deepcopy(DEFAULT_CONFIG)
        config["config_version"] = 4
        config["provider_settings"]["computer_use_local_permissions"]["member"] = member
        config_path.write_text(json.dumps(config), encoding="utf-8")

        loaded = AstrBotConfig(config_path=str(config_path))

        assert (
            loaded["provider_settings"]["computer_use_local_permissions"]["member"]
            == member
        )

    def test_first_deploy_flag(self, temp_config_path, minimal_default_config):
        """Test first_deploy flag is set for new config."""
        config = AstrBotConfig(
            config_path=temp_config_path, default_config=minimal_default_config
        )

        assert hasattr(config, "first_deploy")
        assert config.first_deploy is True

    def test_init_with_schema(self, temp_config_path):
        """Test initialization with schema."""
        schema = {
            "test_field": {
                "type": "string",
                "default": "test_value",
            },
            "nested": {
                "type": "object",
                "items": {
                    "enabled": {"type": "bool"},
                    "count": {"type": "int"},
                },
            },
        }

        config = AstrBotConfig(config_path=temp_config_path, schema=schema)

        assert config.test_field == "test_value"
        assert config.nested["enabled"] is False
        assert config.nested["count"] == 0

    def test_dot_notation_access(self, temp_config_path, minimal_default_config):
        """Test accessing config values using dot notation."""
        config = AstrBotConfig(
            config_path=temp_config_path, default_config=minimal_default_config
        )

        assert config.platform_settings is not None
        assert config.non_existent_field is None

    def test_setattr_updates_config(self, temp_config_path, minimal_default_config):
        """Test that setting attributes updates config."""
        config = AstrBotConfig(
            config_path=temp_config_path, default_config=minimal_default_config
        )

        config.new_field = "new_value"

        assert config.new_field == "new_value"

    def test_delattr_removes_field(self, temp_config_path, minimal_default_config):
        """Test that deleting attributes removes them."""
        config = AstrBotConfig(
            config_path=temp_config_path, default_config=minimal_default_config
        )
        config.temp_field = "temp"

        del config.temp_field

        # Accessing a deleted field returns None due to __getattr__
        assert config.temp_field is None
        # But the field is removed from the dict
        assert "temp_field" not in config

    def test_delattr_saves_config(self, temp_config_path, minimal_default_config):
        """Test that deleting attributes saves config to file."""
        config = AstrBotConfig(
            config_path=temp_config_path, default_config=minimal_default_config
        )
        config.temp_field = "temp"
        del config.temp_field

        with open(temp_config_path, encoding="utf-8-sig") as f:
            loaded_config = json.load(f)

        assert "temp_field" not in loaded_config

    def test_check_exist(self, temp_config_path, minimal_default_config):
        """Test check_exist method."""
        config = AstrBotConfig(
            config_path=temp_config_path, default_config=minimal_default_config
        )

        assert config.check_exist() is True

        # Create a path that definitely doesn't exist
        import pathlib

        temp_dir = pathlib.Path(temp_config_path).parent
        non_existent_path = str(temp_dir / "non_existent_config.json")

        # Check that the file doesn't exist before creating config
        assert not os.path.exists(non_existent_path)

        # Create config which will auto-create the file
        config2 = AstrBotConfig(
            config_path=non_existent_path, default_config=minimal_default_config
        )

        # Now it exists
        assert config2.check_exist() is True
        assert os.path.exists(non_existent_path)

    @pytest.mark.parametrize("existing_empty_file", [False, True])
    def test_empty_dashboard_password_generates_random_password(
        self, temp_config_path, existing_empty_file
    ):
        """Test that an empty dashboard password is replaced with a random password."""
        default_config = {
            "dashboard": {
                "username": "astrbot",
                "password": "",
            },
        }

        if existing_empty_file:
            Path(temp_config_path).write_text("{}", encoding="utf-8")

        config = AstrBotConfig(
            config_path=temp_config_path,
            default_config=default_config,
        )

        assert default_config["dashboard"] == {"username": "astrbot", "password": ""}
        generated_password = getattr(config, "_generated_dashboard_password", None)
        assert isinstance(generated_password, str)
        validate_dashboard_password(generated_password)
        assert verify_dashboard_password(
            config["dashboard"]["pbkdf2_password"],
            generated_password,
        )
        assert config["dashboard"]["pbkdf2_password"].startswith(
            "pbkdf2_sha256$600000$"
        )
        assert config["dashboard"]["password_change_required"] is True
        assert config["dashboard"]["password_storage_upgraded"] is True
        assert (
            getattr(config, "_generated_dashboard_password_change_required", False)
            is True
        )
        assert not verify_dashboard_password(
            config["dashboard"]["pbkdf2_password"],
            DEFAULT_DASHBOARD_PASSWORD,
        )
        assert verify_dashboard_password(
            config["dashboard"]["password"],
            generated_password,
        )

        # A first deployment with --reset-password should issue only one password.
        initial_hash = config["dashboard"]["pbkdf2_password"]
        config.reset_dashboard_password()
        assert config["dashboard"]["pbkdf2_password"] == initial_hash
        assert config._generated_dashboard_password == generated_password

    def test_empty_dashboard_password_uses_initial_password_env(
        self, temp_config_path, monkeypatch
    ):
        """Test that the generated dashboard password can be provided by env."""
        env_password = "CustomInitial123"
        monkeypatch.setenv("ASTRBOT_DASHBOARD_INITIAL_PASSWORD", env_password)
        default_config = {
            "dashboard": {
                "username": "astrbot",
                "password": "",
            },
        }

        config = AstrBotConfig(
            config_path=temp_config_path,
            default_config=default_config,
        )

        assert getattr(config, "_generated_dashboard_password", None) == env_password
        assert verify_dashboard_password(
            config["dashboard"]["pbkdf2_password"],
            env_password,
        )
        assert verify_dashboard_password(
            config["dashboard"]["password"],
            env_password,
        )
        assert config["dashboard"]["password_change_required"] is True

    def test_initial_dashboard_password_env_must_be_valid(
        self, temp_config_path, monkeypatch
    ):
        """Test that weak env-provided initial passwords fail fast."""
        monkeypatch.setenv("ASTRBOT_DASHBOARD_INITIAL_PASSWORD", "weak")
        default_config = {
            "dashboard": {
                "username": "astrbot",
                "password": "",
            },
        }

        with pytest.raises(ValueError, match="Password must be at least"):
            AstrBotConfig(
                config_path=temp_config_path,
                default_config=default_config,
            )

    def test_password_change_required_does_not_rotate_existing_password(
        self, temp_config_path
    ):
        """A pending password change must not silently rotate the stored password."""
        default_config = {
            "dashboard": {
                "username": "astrbot",
                "password": "",
                "pbkdf2_password": "",
                "password_storage_upgraded": False,
                "password_change_required": False,
            },
        }
        stored_pbkdf2 = "pbkdf2_sha256$600000$00$00"
        with open(temp_config_path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "dashboard": {
                        "username": "astrbot",
                        "password": "",
                        "pbkdf2_password": stored_pbkdf2,
                        "password_storage_upgraded": True,
                        "password_change_required": True,
                    }
                },
                f,
            )

        config = AstrBotConfig(
            config_path=temp_config_path,
            default_config=default_config,
        )

        assert getattr(config, "_generated_dashboard_password", None) is None
        assert config["dashboard"]["pbkdf2_password"] == stored_pbkdf2
        assert config["dashboard"]["password_change_required"] is True
        assert config["dashboard"]["password_storage_upgraded"] is True
        assert (
            getattr(config, "_dashboard_password_change_required_from_config", False)
            is True
        )

    def test_password_change_required_is_stable_across_reloads(self, temp_config_path):
        """Repeated constructions must not rotate a pending generated password (issue #9662)."""
        default_config = {
            "dashboard": {
                "username": "astrbot",
                "password": "",
                "pbkdf2_password": "",
                "password_storage_upgraded": False,
                "password_change_required": False,
            },
        }
        with open(temp_config_path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "dashboard": {
                        "username": "astrbot",
                        "password": "",
                        "pbkdf2_password": "pbkdf2_sha256$600000$00$00",
                        "password_storage_upgraded": True,
                        "password_change_required": True,
                    }
                },
                f,
            )

        first = AstrBotConfig(
            config_path=temp_config_path,
            default_config=default_config,
        )
        second = AstrBotConfig(
            config_path=temp_config_path,
            default_config=default_config,
        )

        assert getattr(first, "_generated_dashboard_password", None) is None
        assert getattr(second, "_generated_dashboard_password", None) is None
        assert (
            first["dashboard"]["pbkdf2_password"]
            == second["dashboard"]["pbkdf2_password"]
        )

    def test_only_explicit_reset_rotates_existing_dashboard_password(
        self, temp_config_path, monkeypatch
    ):
        """Loading a config must neither consume a process flag nor reset credentials."""
        old_password = "OldPassword123"
        default_config = {
            "dashboard": {
                "username": "astrbot",
                "password": "",
                "pbkdf2_password": "",
            },
        }
        with open(temp_config_path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "dashboard": {
                        "username": "astrbot",
                        "password": hash_md5_dashboard_password(old_password),
                        "pbkdf2_password": hash_dashboard_password(old_password),
                        "password_change_required": False,
                        "password_storage_upgraded": True,
                    }
                },
                f,
            )

        monkeypatch.setenv("ASTRBOT_RESET_DASHBOARD_PASSWORD", "1")
        config = AstrBotConfig(
            config_path=temp_config_path,
            default_config=default_config,
        )
        assert os.environ["ASTRBOT_RESET_DASHBOARD_PASSWORD"] == "1"
        assert verify_dashboard_password(
            config["dashboard"]["pbkdf2_password"], old_password
        )

        config.reset_dashboard_password()
        generated_password = getattr(config, "_generated_dashboard_password", None)

        assert isinstance(generated_password, str)
        assert config["dashboard"]["password_change_required"] is True
        assert config["dashboard"]["password_storage_upgraded"] is True
        assert os.environ["ASTRBOT_RESET_DASHBOARD_PASSWORD"] == "1"
        saved = Path(temp_config_path).read_text(encoding="utf-8-sig")
        assert generated_password not in saved
        assert json.loads(saved)["dashboard"] == config["dashboard"]
        assert verify_dashboard_password(
            config["dashboard"]["pbkdf2_password"], generated_password
        )
        assert not verify_dashboard_password(
            config["dashboard"]["pbkdf2_password"], old_password
        )
        assert verify_dashboard_password(
            config["dashboard"]["password"], generated_password
        )

    def test_legacy_astrbot_user_without_change_flag_keeps_legacy_password(
        self, temp_config_path
    ):
        """Test old MD5 configs keep legacy auth until the manual upgrade."""
        default_config = {
            "dashboard": {
                "username": "astrbot",
                "password": "",
                "pbkdf2_password": "",
            },
        }
        with open(temp_config_path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "dashboard": {
                        "username": "astrbot",
                        "password": "77b90590a8945a7d36c963981a307dc9",
                    }
                },
                f,
            )

        config = AstrBotConfig(
            config_path=temp_config_path,
            default_config=default_config,
        )
        generated_password = getattr(config, "_generated_dashboard_password", None)

        assert generated_password is None
        assert config["dashboard"]["pbkdf2_password"] == ""
        assert verify_dashboard_password(
            config["dashboard"]["password"], DEFAULT_DASHBOARD_PASSWORD
        )

    def test_legacy_md5_password_requires_plain_password(self):
        """Test that a leaked legacy MD5 hash cannot be used as the login password."""
        legacy_hash = "77b90590a8945a7d36c963981a307dc9"

        assert verify_dashboard_password(legacy_hash, DEFAULT_DASHBOARD_PASSWORD)
        assert not verify_dashboard_password(legacy_hash, legacy_hash)


class TestConfigValidation:
    """Tests for config validation and integrity checking."""

    def test_insert_missing_config_items(
        self, temp_config_path, minimal_default_config
    ):
        """Test that missing config items are inserted with default values."""
        existing_config = {"config_version": 2}
        with open(temp_config_path, "w", encoding="utf-8-sig") as f:
            json.dump(existing_config, f)

        config = AstrBotConfig(
            config_path=temp_config_path, default_config=minimal_default_config
        )

        assert "platform_settings" in config
        assert "provider_settings" in config

    def test_replace_none_with_default(self, temp_config_path, minimal_default_config):
        """Test that None values are replaced with defaults."""
        existing_config = {
            "config_version": 2,
            "platform_settings": None,
            "provider_settings": None,
        }
        with open(temp_config_path, "w", encoding="utf-8-sig") as f:
            json.dump(existing_config, f)

        AstrBotConfig(
            config_path=temp_config_path, default_config=minimal_default_config
        )

        # Reload to verify the values were replaced
        config2 = AstrBotConfig(
            config_path=temp_config_path, default_config=minimal_default_config
        )

        assert config2.platform_settings is not None
        assert config2.provider_settings is not None

    def test_reorder_config_keys(self, temp_config_path, minimal_default_config):
        """Test that config keys are reordered to match default."""
        existing_config = {
            "provider_settings": {"enable": True},
            "config_version": 2,
            "platform_settings": {"unique_session": False},
        }
        with open(temp_config_path, "w", encoding="utf-8-sig") as f:
            json.dump(existing_config, f)

        AstrBotConfig(
            config_path=temp_config_path, default_config=minimal_default_config
        )

        with open(temp_config_path, encoding="utf-8-sig") as f:
            loaded_config = json.load(f)

        keys = list(loaded_config.keys())
        assert keys[0] == "config_version"
        assert keys[1] == "platform_settings"
        assert keys[2] == "provider_settings"

    def test_remove_unknown_config_keys(self, temp_config_path, minimal_default_config):
        """Test that unknown config keys are removed."""
        existing_config = {
            "config_version": 2,
            "platform_settings": {},
            "unknown_key": "should_be_removed",
        }
        with open(temp_config_path, "w", encoding="utf-8-sig") as f:
            json.dump(existing_config, f)

        config = AstrBotConfig(
            config_path=temp_config_path, default_config=minimal_default_config
        )

        assert "unknown_key" not in config

    def test_nested_config_validation(self, temp_config_path):
        """Test validation of nested config structures."""
        default_config = {
            "nested": {
                "level1": {
                    "level2": {
                        "value": 42,
                    },
                },
            },
        }

        existing_config = {
            "nested": {
                "level1": {},  # Missing level2
            },
        }
        with open(temp_config_path, "w", encoding="utf-8-sig") as f:
            json.dump(existing_config, f)

        config = AstrBotConfig(
            config_path=temp_config_path, default_config=default_config
        )

        assert "level2" in config.nested["level1"]
        assert config.nested["level1"]["level2"]["value"] == 42

    def test_integrity_log_does_not_include_inserted_secret_value(
        self, temp_config_path, monkeypatch
    ):
        """Default values may contain secrets and should not be logged."""
        from astrbot.core.config import astrbot_config

        existing_config = {}
        default_config = {"api_key": "secret-value"}
        messages = []
        with open(temp_config_path, "w", encoding="utf-8-sig") as f:
            json.dump(existing_config, f)

        def capture_info(message, *args):
            messages.append(message % args if args else message)

        monkeypatch.setattr(astrbot_config.logger, "info", capture_info)

        AstrBotConfig(config_path=temp_config_path, default_config=default_config)

        assert messages
        assert all("secret-value" not in message for message in messages)
        assert all("api_key" not in message for message in messages)
        assert any("Config key missing" in message for message in messages)


class TestConfigHotReload:
    """Tests for config hot reload functionality."""

    def test_save_config(self, temp_config_path, minimal_default_config):
        """Test saving config to file."""
        config = AstrBotConfig(
            config_path=temp_config_path, default_config=minimal_default_config
        )
        config.new_field = "new_value"
        config.save_config()

        with open(temp_config_path, encoding="utf-8-sig") as f:
            loaded_config = json.load(f)

        assert loaded_config["new_field"] == "new_value"

    @pytest.mark.asyncio
    async def test_save_config_async_keeps_event_loop_responsive(
        self, temp_config_path, minimal_default_config, monkeypatch
    ):
        config = AstrBotConfig(
            config_path=temp_config_path, default_config=minimal_default_config
        )
        write_started = threading.Event()
        finish_write = threading.Event()
        original_fsync = os.fsync

        def blocking_fsync(fd):
            write_started.set()
            assert finish_write.wait(timeout=5)
            original_fsync(fd)

        monkeypatch.setattr(os, "fsync", blocking_fsync)
        config["async_field"] = "saved"

        save_task = asyncio.create_task(config.save_config_async())
        assert await asyncio.to_thread(write_started.wait, 5)
        await asyncio.sleep(0)
        assert not save_task.done()

        finish_write.set()
        await save_task

        with open(temp_config_path, encoding="utf-8-sig") as f:
            assert json.load(f)["async_field"] == "saved"

    @pytest.mark.asyncio
    async def test_save_config_async_writes_stable_snapshot(
        self, temp_config_path, minimal_default_config, monkeypatch
    ):
        config = AstrBotConfig(
            config_path=temp_config_path, default_config=minimal_default_config
        )
        dump_started = threading.Event()
        finish_dump = threading.Event()
        original_dump = json.dump

        def blocking_dump(snapshot, file_obj, **kwargs):
            dump_started.set()
            assert finish_dump.wait(timeout=5)
            original_dump(snapshot, file_obj, **kwargs)

        monkeypatch.setattr(json, "dump", blocking_dump)
        config["snapshot_field"] = "captured"

        save_task = asyncio.create_task(config.save_config_async())
        assert await asyncio.to_thread(dump_started.wait, 5)
        config["snapshot_field"] = "changed-after-save-started"
        finish_dump.set()
        await save_task

        with open(temp_config_path, encoding="utf-8-sig") as f:
            assert json.load(f)["snapshot_field"] == "captured"

    @pytest.mark.asyncio
    async def test_save_config_async_does_not_block_next_snapshot_during_replace(
        self, temp_config_path, minimal_default_config, monkeypatch
    ):
        config = AstrBotConfig(
            config_path=temp_config_path, default_config=minimal_default_config
        )
        first_replace_started = threading.Event()
        finish_first_replace = threading.Event()
        replace_call_count = 0
        replace_call_lock = threading.Lock()
        original_replace = os.replace

        def blocking_replace(source, destination):
            nonlocal replace_call_count
            with replace_call_lock:
                replace_call_count += 1
                call_number = replace_call_count
            if call_number == 1:
                first_replace_started.set()
                if not finish_first_replace.wait(timeout=2):
                    raise TimeoutError("event loop could not prepare the next snapshot")
            original_replace(source, destination)

        monkeypatch.setattr(os, "replace", blocking_replace)
        config["replace_order"] = "older"
        older_save = asyncio.create_task(config.save_config_async())
        assert await asyncio.to_thread(first_replace_started.wait, 5)

        config["replace_order"] = "newer"
        newer_save = asyncio.create_task(config.save_config_async())
        await asyncio.sleep(0)
        finish_first_replace.set()
        await asyncio.gather(older_save, newer_save)

        with open(temp_config_path, encoding="utf-8-sig") as f:
            assert json.load(f)["replace_order"] == "newer"

    @pytest.mark.asyncio
    async def test_save_config_async_discards_older_late_write(
        self, temp_config_path, minimal_default_config, monkeypatch
    ):
        config = AstrBotConfig(
            config_path=temp_config_path, default_config=minimal_default_config
        )
        first_write_started = threading.Event()
        finish_first_write = threading.Event()
        fsync_call_count = 0
        fsync_call_lock = threading.Lock()
        original_fsync = os.fsync

        def reorder_fsync(fd):
            nonlocal fsync_call_count
            with fsync_call_lock:
                fsync_call_count += 1
                call_number = fsync_call_count
            if call_number == 1:
                first_write_started.set()
                assert finish_first_write.wait(timeout=5)
            original_fsync(fd)

        monkeypatch.setattr(os, "fsync", reorder_fsync)
        config["save_order"] = "older"
        older_save = asyncio.create_task(config.save_config_async())
        assert await asyncio.to_thread(first_write_started.wait, 5)

        config["save_order"] = "newer"
        newer_save_committed = await config.save_config_async()
        finish_first_write.set()
        older_save_committed = await older_save

        assert newer_save_committed is True
        assert older_save_committed is False
        with open(temp_config_path, encoding="utf-8-sig") as f:
            assert json.load(f)["save_order"] == "newer"

    @pytest.mark.asyncio
    async def test_save_config_commits_older_snapshot_when_newer_write_fails(
        self, temp_config_path, minimal_default_config, monkeypatch
    ):
        config = AstrBotConfig(
            config_path=temp_config_path, default_config=minimal_default_config
        )
        first_write_started = threading.Event()
        finish_first_write = threading.Event()
        fsync_call_count = 0
        fsync_call_lock = threading.Lock()
        original_fsync = os.fsync

        def fail_newer_fsync(fd):
            nonlocal fsync_call_count
            with fsync_call_lock:
                fsync_call_count += 1
                call_number = fsync_call_count
            if call_number == 1:
                first_write_started.set()
                assert finish_first_write.wait(timeout=5)
                original_fsync(fd)
                return
            raise OSError("simulated newer fsync failure")

        monkeypatch.setattr(os, "fsync", fail_newer_fsync)
        config["save_order"] = "older-valid"
        older_save = asyncio.create_task(asyncio.to_thread(config.save_config))
        assert await asyncio.to_thread(first_write_started.wait, 5)

        config["save_order"] = "newer-failed"
        with pytest.raises(OSError, match="simulated newer fsync failure"):
            await config.save_config_async()

        finish_first_write.set()
        await older_save

        with open(temp_config_path, encoding="utf-8-sig") as f:
            assert json.load(f)["save_order"] == "older-valid"

    def test_save_config_with_replace(self, temp_config_path, minimal_default_config):
        """Test saving config with replacement."""
        config = AstrBotConfig(
            config_path=temp_config_path, default_config=minimal_default_config
        )

        replacement_config = {
            "replaced": True,
            "extra_field": "value",
        }
        config.save_config(replace_config=replacement_config)

        with open(temp_config_path, encoding="utf-8-sig") as f:
            loaded_config = json.load(f)

        # The replacement config is merged with existing config
        assert loaded_config["replaced"] is True
        assert loaded_config["extra_field"] == "value"
        # Original fields are preserved because update merges
        assert "platform_settings" in loaded_config

    def test_save_config_preserves_existing_file_when_write_fails(
        self, temp_config_path, minimal_default_config, monkeypatch
    ):
        """Config saves should not corrupt the existing file on write failure."""
        config = AstrBotConfig(
            config_path=temp_config_path, default_config=minimal_default_config
        )
        with open(temp_config_path, encoding="utf-8-sig") as f:
            original_content = f.read()

        def failing_dump(*args, **kwargs):
            file_obj = args[1]
            file_obj.write("{")
            raise RuntimeError("simulated interrupted write")

        config.new_field = "new_value"
        monkeypatch.setattr(
            "astrbot.core.config.astrbot_config.json.dump",
            failing_dump,
        )

        with pytest.raises(RuntimeError, match="simulated interrupted write"):
            config.save_config()

        with open(temp_config_path, encoding="utf-8-sig") as f:
            assert f.read() == original_content
        assert [
            entry.name
            for entry in os.scandir(os.path.dirname(temp_config_path))
            if entry.name != os.path.basename(temp_config_path)
        ] == []

    def test_modification_persists_after_reload(
        self, temp_config_path, minimal_default_config
    ):
        """Test that modifications persist after reloading."""
        config1 = AstrBotConfig(
            config_path=temp_config_path, default_config=minimal_default_config
        )
        config1.platform_settings["unique_session"] = True
        config1.save_config()

        config2 = AstrBotConfig(
            config_path=temp_config_path, default_config=minimal_default_config
        )

        assert config2.platform_settings["unique_session"] is True


class TestConfigSchemaToDefault:
    """Tests for schema to default config conversion."""

    def test_convert_schema_with_defaults(self, temp_config_path):
        """Test converting schema with explicit defaults."""
        schema = {
            "string_field": {"type": "string", "default": "custom"},
            "int_field": {"type": "int", "default": 100},
            "bool_field": {"type": "bool", "default": True},
        }

        config = AstrBotConfig(config_path=temp_config_path, schema=schema)

        assert config.string_field == "custom"
        assert config.int_field == 100
        assert config.bool_field is True

    def test_convert_schema_without_defaults(self, temp_config_path):
        """Test converting schema using default value map."""
        schema = {
            "string_field": {"type": "string"},
            "int_field": {"type": "int"},
            "bool_field": {"type": "bool"},
        }

        config = AstrBotConfig(config_path=temp_config_path, schema=schema)

        assert config.string_field == DEFAULT_VALUE_MAP["string"]
        assert config.int_field == DEFAULT_VALUE_MAP["int"]
        assert config.bool_field == DEFAULT_VALUE_MAP["bool"]

    def test_unsupported_schema_type_raises_error(self, temp_config_path):
        """Test that unsupported schema types raise error."""
        schema = {
            "field": {"type": "unsupported_type"},
        }

        with pytest.raises(TypeError, match="不受支持的配置类型"):
            AstrBotConfig(config_path=temp_config_path, schema=schema)

    def test_template_list_type(self, temp_config_path):
        """Test template_list schema type."""
        schema = {
            "templates": {"type": "template_list", "default": []},
        }

        config = AstrBotConfig(config_path=temp_config_path, schema=schema)

        assert config.templates == []

    def test_nested_object_schema(self, temp_config_path):
        """Test nested object schema conversion."""
        schema = {
            "nested": {
                "type": "object",
                "items": {
                    "field1": {"type": "string"},
                    "field2": {"type": "int"},
                },
            },
        }

        config = AstrBotConfig(config_path=temp_config_path, schema=schema)

        assert config.nested["field1"] == ""
        assert config.nested["field2"] == 0


class TestConfigMetadataI18n:
    """Tests for i18n utils."""

    def test_get_i18n_key(self):
        """Test generating i18n key."""
        key = ConfigMetadataI18n._get_i18n_key(
            group="ai_group",
            section="general",
            field="enable",
            attr="description",
        )

        assert key == "ai_group.general.enable.description"

    def test_get_i18n_key_without_field(self):
        """Test generating i18n key without field."""
        key = ConfigMetadataI18n._get_i18n_key(
            group="ai_group",
            section="general",
            field="",
            attr="description",
        )

        assert key == "ai_group.general.description"

    def test_convert_to_i18n_keys_simple(self):
        """Test converting simple metadata to i18n keys."""
        metadata = {
            "ai_group": {
                "name": "AI Settings",
                "metadata": {
                    "general": {
                        "description": "General settings",
                        "items": {
                            "enable": {
                                "description": "Enable feature",
                                "type": "bool",
                                "default": True,
                            },
                        },
                    },
                },
            },
        }

        result = ConfigMetadataI18n.convert_to_i18n_keys(metadata)

        assert result["ai_group"]["name"] == "ai_group.name"
        assert (
            result["ai_group"]["metadata"]["general"]["description"]
            == "ai_group.general.description"
        )
        assert (
            result["ai_group"]["metadata"]["general"]["items"]["enable"]["description"]
            == "ai_group.general.enable.description"
        )

    def test_convert_to_i18n_keys_with_hint(self):
        """Test converting metadata with hint."""
        metadata = {
            "group": {
                "metadata": {
                    "section": {
                        "hint": "This is a hint",
                        "items": {
                            "field": {
                                "hint": "Field hint",
                                "type": "string",
                            },
                        },
                    },
                },
            },
        }

        result = ConfigMetadataI18n.convert_to_i18n_keys(metadata)

        assert result["group"]["metadata"]["section"]["hint"] == "group.section.hint"
        assert (
            result["group"]["metadata"]["section"]["items"]["field"]["hint"]
            == "group.section.field.hint"
        )

    @pytest.mark.parametrize("attribute", ["labels", "subtitles"])
    def test_convert_to_i18n_keys_with_option_text(self, attribute):
        """Test converting dropdown option text to translation keys."""
        metadata = {
            "group": {
                "metadata": {
                    "section": {
                        "items": {
                            "field": {
                                attribute: ["Text1", "Text2"],
                                "type": "string",
                            },
                        },
                    },
                },
            },
        }

        result = ConfigMetadataI18n.convert_to_i18n_keys(metadata)

        assert (
            result["group"]["metadata"]["section"]["items"]["field"][attribute]
            == f"group.section.field.{attribute}"
        )

    def test_convert_to_i18n_keys_nested_items(self):
        """Test converting metadata with nested items."""
        metadata = {
            "group": {
                "metadata": {
                    "section": {
                        "items": {
                            "nested": {
                                "description": "Nested field",
                                "type": "object",
                                "items": {
                                    "inner": {
                                        "description": "Inner field",
                                        "type": "string",
                                    },
                                },
                            },
                        },
                    },
                },
            },
        }

        result = ConfigMetadataI18n.convert_to_i18n_keys(metadata)

        assert (
            result["group"]["metadata"]["section"]["items"]["nested"]["description"]
            == "group.section.nested.description"
        )
        assert (
            result["group"]["metadata"]["section"]["items"]["nested"]["items"]["inner"][
                "description"
            ]
            == "group.section.nested.inner.description"
        )

    def test_convert_to_i18n_keys_preserves_non_i18n_fields(self):
        """Test that non-i18n fields are preserved."""
        metadata = {
            "group": {
                "metadata": {
                    "section": {
                        "items": {
                            "field": {
                                "description": "Field description",
                                "type": "string",
                                "other_field": "preserve this",
                            },
                        },
                    },
                },
            },
        }

        result = ConfigMetadataI18n.convert_to_i18n_keys(metadata)

        assert (
            result["group"]["metadata"]["section"]["items"]["field"]["other_field"]
            == "preserve this"
        )

    def test_convert_to_i18n_keys_with_name(self):
        """Test converting metadata with name field."""
        metadata = {
            "group": {
                "metadata": {
                    "section": {
                        "items": {
                            "field": {
                                "name": "Field Name",
                                "type": "string",
                            },
                        },
                    },
                },
            },
        }

        result = ConfigMetadataI18n.convert_to_i18n_keys(metadata)

        assert (
            result["group"]["metadata"]["section"]["items"]["field"]["name"]
            == "group.section.field.name"
        )


class TestDictTypeConfigIntegrity:
    """Tests for preserving user content in dict-type ("type": "dict") config items.

    See https://github.com/AstrBotDevs/AstrBot/issues/9512.
    """

    def test_dict_type_config_preserved_on_reload(self, temp_config_path):
        """Test that user key-value pairs survive a plugin reload."""
        schema = {
            "user_map": {
                "type": "dict",
                "default": {},
                "description": "free-form key-value pairs",
            },
        }

        config = AstrBotConfig(config_path=temp_config_path, schema=schema)
        config["user_map"] = {"group_a": "123", "group_b": "456"}
        config.save_config()

        reloaded = AstrBotConfig(config_path=temp_config_path, schema=schema)

        assert reloaded["user_map"] == {"group_a": "123", "group_b": "456"}

        with open(temp_config_path, encoding="utf-8-sig") as f:
            assert json.load(f)["user_map"] == {
                "group_a": "123",
                "group_b": "456",
            }

    def test_nested_dict_type_config_preserved_on_reload(self, temp_config_path):
        """Test that dict items nested inside objects are preserved."""
        schema = {
            "section": {
                "type": "object",
                "items": {
                    "enabled": {"type": "bool"},
                    "mapping": {"type": "dict"},
                },
            },
        }

        config = AstrBotConfig(config_path=temp_config_path, schema=schema)
        config["section"]["mapping"] = {"key1": "value1"}
        config.save_config()

        reloaded = AstrBotConfig(config_path=temp_config_path, schema=schema)

        assert reloaded["section"]["enabled"] is False
        assert reloaded["section"]["mapping"] == {"key1": "value1"}

    def test_dict_type_config_with_non_empty_default_preserved_on_reload(
        self, temp_config_path
    ):
        """Test that user keys survive reload when the dict default is non-empty."""
        schema = {
            "user_map": {
                "type": "dict",
                "default": {"preset_a": "1"},
            },
        }

        config = AstrBotConfig(config_path=temp_config_path, schema=schema)
        config["user_map"] = {"preset_a": "2", "user_added": "3"}
        config.save_config()

        reloaded = AstrBotConfig(config_path=temp_config_path, schema=schema)

        assert reloaded["user_map"] == {"preset_a": "2", "user_added": "3"}

    def test_object_with_empty_items_still_removes_stale_keys(self, temp_config_path):
        """Test that object entries with empty items still drop unknown keys."""
        schema = {
            "section": {"type": "object", "items": {}},
        }

        config = AstrBotConfig(config_path=temp_config_path, schema=schema)
        config["section"] = {"user_key": "value"}
        config.save_config()

        reloaded = AstrBotConfig(config_path=temp_config_path, schema=schema)

        assert reloaded["section"] == {}

    def test_stale_keys_in_structured_dict_still_removed(self):
        """Test that non-empty reference dicts still drop unknown keys."""
        refer_conf = {"structured": {"keep": 1}}
        conf = {"structured": {"keep": 2, "stale": 3}}

        config = AstrBotConfig.__new__(AstrBotConfig)
        has_new = config.check_config_integrity(refer_conf, conf)

        assert has_new is True
        assert conf["structured"] == {"keep": 2}

    def test_dict_type_config_non_dict_value_reset_to_default(self, temp_config_path):
        """Test that a non-dict value stored in a dict item is reset to default."""
        schema = {
            "user_map": {"type": "dict"},
        }

        existing_config = {"user_map": "corrupted"}
        with open(temp_config_path, "w", encoding="utf-8-sig") as f:
            json.dump(existing_config, f)

        config = AstrBotConfig(config_path=temp_config_path, schema=schema)

        assert config["user_map"] == {}


class TestExternalDashboardAuthPreservation:
    """Tests preserving external CLI dashboard auth updates across saves and sync."""

    @staticmethod
    def _init_cli_config(tmp_path, monkeypatch):
        (tmp_path / ".astrbot").touch()
        data_dir = tmp_path / "data"
        data_dir.mkdir()
        config_path = data_dir / "cmd_config.json"
        monkeypatch.delenv("ASTRBOT_ROOT", raising=False)
        monkeypatch.chdir(tmp_path)
        config = AstrBotConfig(
            config_path=str(config_path),
            default_config=copy.deepcopy(DEFAULT_CONFIG),
        )
        return config, config_path

    @staticmethod
    def _run_cli_password(new_password: str, username: str | None = None):
        from click.testing import CliRunner

        from astrbot.cli.commands.cmd_password import password

        args = ["--username", username] if username is not None else []
        result = CliRunner().invoke(
            password,
            args,
            input=f"{new_password}\n{new_password}\n",
        )
        assert result.exit_code == 0, result.output

    def test_save_config_preserves_external_cli_dashboard_password_and_username(
        self, tmp_path, monkeypatch
    ):
        config, config_path = self._init_cli_config(tmp_path, monkeypatch)

        self._run_cli_password("CliChangedPass123", username="cli_admin")

        config["log_level"] = "DEBUG"
        config.save_config()

        persisted = json.loads(config_path.read_text(encoding="utf-8-sig"))
        assert persisted["log_level"] == "DEBUG"
        for dashboard in (persisted["dashboard"], config["dashboard"]):
            assert dashboard["username"] == "cli_admin"
            assert verify_dashboard_password(
                dashboard["pbkdf2_password"], "CliChangedPass123"
            )
            assert verify_dashboard_password(dashboard["password"], "CliChangedPass123")
            assert dashboard["password_storage_upgraded"] is True
            assert dashboard["password_change_required"] is False

    @pytest.mark.asyncio
    async def test_save_config_async_preserves_late_external_cli_password_change(
        self, tmp_path, monkeypatch
    ):
        config, config_path = self._init_cli_config(tmp_path, monkeypatch)
        main_thread = threading.current_thread()
        fsync_started = threading.Event()
        release_fsync = threading.Event()
        blocked_once = False
        blocked_lock = threading.Lock()
        original_fsync = os.fsync

        def blocking_fsync(fd):
            nonlocal blocked_once
            should_block = False
            if threading.current_thread() is not main_thread:
                with blocked_lock:
                    if not blocked_once:
                        blocked_once = True
                        should_block = True
            if should_block:
                fsync_started.set()
                assert release_fsync.wait(timeout=5)
            original_fsync(fd)

        monkeypatch.setattr(os, "fsync", blocking_fsync)
        config["log_level"] = "WARNING"

        save_task = asyncio.create_task(config.save_config_async())
        assert await asyncio.to_thread(fsync_started.wait, 5)
        self._run_cli_password("CliLatePass1234")
        release_fsync.set()
        assert await save_task is True

        persisted = json.loads(config_path.read_text(encoding="utf-8-sig"))
        assert persisted["log_level"] == "WARNING"
        for dashboard in (persisted["dashboard"], config["dashboard"]):
            assert verify_dashboard_password(
                dashboard["pbkdf2_password"], "CliLatePass1234"
            )
            assert verify_dashboard_password(dashboard["password"], "CliLatePass1234")
            assert dashboard["password_storage_upgraded"] is True
            assert dashboard["password_change_required"] is False

    def test_save_config_keeps_explicit_in_memory_dashboard_password_change(
        self, tmp_path, monkeypatch
    ):
        config, config_path = self._init_cli_config(tmp_path, monkeypatch)

        new_password = "WebUiChangedPass123"
        config["dashboard"]["username"] = "webui_admin"
        config["dashboard"]["pbkdf2_password"] = hash_dashboard_password(new_password)
        config["dashboard"]["password"] = hash_md5_dashboard_password(new_password)
        config["dashboard"]["password_storage_upgraded"] = True
        config["dashboard"]["password_change_required"] = False
        config.save_config()

        persisted = json.loads(config_path.read_text(encoding="utf-8-sig"))
        assert persisted["dashboard"]["username"] == "webui_admin"
        assert verify_dashboard_password(
            persisted["dashboard"]["pbkdf2_password"], new_password
        )
        assert verify_dashboard_password(
            persisted["dashboard"]["password"], new_password
        )
        assert persisted["dashboard"]["password_change_required"] is False

    def test_save_config_merges_in_memory_username_with_external_password_change(
        self, tmp_path, monkeypatch
    ):
        config, config_path = self._init_cli_config(tmp_path, monkeypatch)

        self._run_cli_password("CliMergedPass123")
        config["dashboard"]["username"] = "webui_user"
        config.save_config()

        persisted = json.loads(config_path.read_text(encoding="utf-8-sig"))
        for dashboard in (persisted["dashboard"], config["dashboard"]):
            assert dashboard["username"] == "webui_user"
            assert verify_dashboard_password(
                dashboard["pbkdf2_password"], "CliMergedPass123"
            )
            assert verify_dashboard_password(dashboard["password"], "CliMergedPass123")

    def test_save_config_tolerates_corrupted_disk_json_without_leaking_secrets(
        self, tmp_path, monkeypatch
    ):
        from astrbot.core.config import astrbot_config

        config, config_path = self._init_cli_config(tmp_path, monkeypatch)
        old_pbkdf2 = config["dashboard"]["pbkdf2_password"]
        old_md5 = config["dashboard"]["password"]
        config_path.write_text("{", encoding="utf-8-sig")

        warnings: list[str] = []

        def capture_warning(message, *args):
            warnings.append(message % args if args else message)

        monkeypatch.setattr(astrbot_config.logger, "warning", capture_warning)
        config["log_level"] = "ERROR"
        config.save_config()

        persisted = json.loads(config_path.read_text(encoding="utf-8-sig"))
        assert persisted["log_level"] == "ERROR"
        assert warnings
        assert all(old_pbkdf2 not in msg for msg in warnings if old_pbkdf2)
        assert all(old_md5 not in msg for msg in warnings if old_md5)

    def test_sync_external_dashboard_auth_changes_adopts_cli_and_keeps_unsaved_memory_edits(
        self, tmp_path, monkeypatch
    ):
        config, _ = self._init_cli_config(tmp_path, monkeypatch)
        assert getattr(config, "_generated_dashboard_password_change_required") is True

        self._run_cli_password("CliSyncedPass123", username="cli_synced_user")
        assert config.sync_external_dashboard_auth_changes() is True
        assert config["dashboard"]["username"] == "cli_synced_user"
        assert verify_dashboard_password(
            config["dashboard"]["pbkdf2_password"], "CliSyncedPass123"
        )
        assert verify_dashboard_password(
            config["dashboard"]["password"], "CliSyncedPass123"
        )
        assert config["dashboard"]["password_change_required"] is False
        assert getattr(config, "_generated_dashboard_password_change_required") is False

        config["dashboard"]["username"] = "unsaved_local"
        self._run_cli_password("CliSecondSyncedPass123")
        assert config.sync_external_dashboard_auth_changes() is True
        assert config["dashboard"]["username"] == "unsaved_local"
        assert verify_dashboard_password(
            config["dashboard"]["pbkdf2_password"], "CliSecondSyncedPass123"
        )
        assert verify_dashboard_password(
            config["dashboard"]["password"], "CliSecondSyncedPass123"
        )

    def test_sync_external_dashboard_auth_changes_does_not_apply_stale_disk_read(
        self, tmp_path, monkeypatch
    ):
        config, config_path = self._init_cli_config(tmp_path, monkeypatch)

        read_started = threading.Event()
        release_read = threading.Event()
        original_read = AstrBotConfig._read_disk_dashboard_auth
        blocked_once = False
        blocked_lock = threading.Lock()

        def blocking_read(cfg, target_path=None):
            nonlocal blocked_once
            should_block = False
            if cfg is config:
                with blocked_lock:
                    if not blocked_once:
                        blocked_once = True
                        should_block = True
            if should_block:
                read_started.set()
                assert release_read.wait(timeout=5)
            return original_read(cfg, target_path)

        monkeypatch.setattr(AstrBotConfig, "_read_disk_dashboard_auth", blocking_read)

        sync_result: list[bool] = []
        sync_thread = threading.Thread(
            target=lambda: sync_result.append(
                config.sync_external_dashboard_auth_changes()
            )
        )
        sync_thread.start()
        assert read_started.wait(timeout=5)

        save_finished = threading.Event()

        def run_save():
            new_password = "NewerRuntimePass123"
            config["dashboard"]["username"] = "runtime_admin"
            config["dashboard"]["pbkdf2_password"] = hash_dashboard_password(
                new_password
            )
            config["dashboard"]["password"] = hash_md5_dashboard_password(new_password)
            config["dashboard"]["password_storage_upgraded"] = True
            config["dashboard"]["password_change_required"] = False
            config.save_config()
            save_finished.set()

        save_thread = threading.Thread(target=run_save)
        save_thread.start()
        assert not save_finished.wait(timeout=0.1)

        release_read.set()
        sync_thread.join(timeout=5)
        save_thread.join(timeout=5)
        assert not sync_thread.is_alive()
        assert not save_thread.is_alive()
        assert sync_result == [False]

        persisted = json.loads(config_path.read_text(encoding="utf-8-sig"))
        for dashboard in (config["dashboard"], persisted["dashboard"]):
            assert dashboard["username"] == "runtime_admin"
            assert verify_dashboard_password(
                dashboard["pbkdf2_password"], "NewerRuntimePass123"
            )
            assert verify_dashboard_password(
                dashboard["password"], "NewerRuntimePass123"
            )

        assert config.sync_external_dashboard_auth_changes() is False
        assert config["dashboard"]["username"] == "runtime_admin"
        assert verify_dashboard_password(
            config["dashboard"]["pbkdf2_password"], "NewerRuntimePass123"
        )
        assert verify_dashboard_password(
            config["dashboard"]["password"], "NewerRuntimePass123"
        )

    def test_save_config_preserves_newer_cli_password_on_write_write_conflict(
        self, tmp_path, monkeypatch
    ):
        from astrbot.core.config import astrbot_config

        config, config_path = self._init_cli_config(tmp_path, monkeypatch)
        webui_password = "WebUiEarlierPass123"
        cli_password = "CliNewerPass1234"
        webui_pbkdf2 = hash_dashboard_password(webui_password)
        webui_md5 = hash_md5_dashboard_password(webui_password)
        config["dashboard"]["pbkdf2_password"] = webui_pbkdf2
        config["dashboard"]["password"] = webui_md5

        self._run_cli_password(cli_password)
        cli_disk = json.loads(config_path.read_text(encoding="utf-8-sig"))["dashboard"]

        warnings: list[str] = []

        def capture_warning(message, *args):
            warnings.append(message % args if args else message)

        monkeypatch.setattr(astrbot_config.logger, "warning", capture_warning)
        config.save_config()

        persisted = json.loads(config_path.read_text(encoding="utf-8-sig"))
        for dashboard in (persisted["dashboard"], config["dashboard"]):
            assert verify_dashboard_password(
                dashboard["pbkdf2_password"], cli_password
            )
            assert verify_dashboard_password(dashboard["password"], cli_password)
        assert warnings
        for secret in (
            webui_password,
            cli_password,
            webui_pbkdf2,
            webui_md5,
            cli_disk["pbkdf2_password"],
            cli_disk["password"],
        ):
            assert all(secret not in msg for msg in warnings if secret)

    @pytest.mark.asyncio
    async def test_sync_external_dashboard_auth_changes_async_keeps_event_loop_responsive(
        self, tmp_path, monkeypatch
    ):
        config, _ = self._init_cli_config(tmp_path, monkeypatch)
        self._run_cli_password("CliAsyncSyncPass123")

        read_started = threading.Event()
        release_read = threading.Event()
        original_read = AstrBotConfig._read_disk_dashboard_auth

        def blocking_read(cfg, target_path=None):
            if cfg is config:
                read_started.set()
                assert release_read.wait(timeout=5)
            return original_read(cfg, target_path)

        monkeypatch.setattr(AstrBotConfig, "_read_disk_dashboard_auth", blocking_read)

        sync_task = asyncio.create_task(
            config.sync_external_dashboard_auth_changes_async()
        )
        assert await asyncio.to_thread(read_started.wait, 5)
        await asyncio.sleep(0)
        assert not sync_task.done()

        release_read.set()
        assert await sync_task is True
        assert verify_dashboard_password(
            config["dashboard"]["pbkdf2_password"], "CliAsyncSyncPass123"
        )

    def test_save_config_tolerates_deeply_nested_disk_json(self, tmp_path, monkeypatch):
        from astrbot.core.config import astrbot_config

        config, config_path = self._init_cli_config(tmp_path, monkeypatch)
        deeply_nested = "[" * 10000 + "]" * 10000
        with pytest.raises(RecursionError):
            json.loads(deeply_nested)
        config_path.write_text(deeply_nested, encoding="utf-8-sig")

        warnings: list[str] = []

        def capture_warning(message, *args):
            warnings.append(message % args if args else message)

        monkeypatch.setattr(astrbot_config.logger, "warning", capture_warning)
        config["log_level"] = "DEBUG"
        config.save_config()

        persisted = json.loads(config_path.read_text(encoding="utf-8-sig"))
        assert persisted["log_level"] == "DEBUG"
        assert any("RecursionError" in msg for msg in warnings)

    def test_runtime_save_and_cli_password_serialize_on_config_file_lock(
        self, tmp_path, monkeypatch
    ):
        from astrbot.cli.commands import cmd_conf

        config, config_path = self._init_cli_config(tmp_path, monkeypatch)
        monkeypatch.setattr(cmd_conf.click, "echo", lambda *_a, **_k: None)

        replace_entered = threading.Event()
        release_replace = threading.Event()
        cli_read_entered = threading.Event()
        original_replace = os.replace
        original_read = cmd_conf._read_config_file
        blocked_once = False
        blocked_lock = threading.Lock()

        def blocking_replace(source, destination):
            nonlocal blocked_once
            should_block = False
            with blocked_lock:
                if not blocked_once:
                    blocked_once = True
                    should_block = True
            if should_block:
                replace_entered.set()
                assert release_replace.wait(timeout=5)
            original_replace(source, destination)

        def signaling_cli_read(target_path):
            cli_read_entered.set()
            return original_read(target_path)

        monkeypatch.setattr(os, "replace", blocking_replace)
        monkeypatch.setattr(cmd_conf, "_read_config_file", signaling_cli_read)

        errors: list[BaseException] = []

        def run_runtime_save():
            try:
                config["log_level"] = "WARNING"
                config.save_config()
            except BaseException as exc:
                errors.append(exc)

        def run_cli_password_update():
            try:
                cmd_conf.set_config.callback(
                    "dashboard.password", "CliDuringReplace123"
                )
            except BaseException as exc:
                errors.append(exc)

        runtime_thread = threading.Thread(target=run_runtime_save)
        cli_thread = threading.Thread(target=run_cli_password_update)
        runtime_thread.start()
        assert replace_entered.wait(timeout=5), f"worker errors: {errors}"

        cli_thread.start()
        assert not cli_read_entered.wait(timeout=0.1)

        release_replace.set()
        runtime_thread.join(timeout=5)
        cli_thread.join(timeout=5)
        assert not runtime_thread.is_alive()
        assert not cli_thread.is_alive()
        assert not errors

        persisted = json.loads(config_path.read_text(encoding="utf-8-sig"))
        assert persisted["log_level"] == "WARNING"
        assert verify_dashboard_password(
            persisted["dashboard"]["pbkdf2_password"], "CliDuringReplace123"
        )
        assert verify_dashboard_password(
            persisted["dashboard"]["password"], "CliDuringReplace123"
        )

    def test_replace_config_file_retries_transient_windows_permission_error(
        self, tmp_path, monkeypatch
    ):
        from astrbot.core.config import astrbot_config
        from astrbot.core.config.astrbot_config import replace_config_file

        src = tmp_path / "src.json"
        dst = tmp_path / "dst.json"
        src.write_text('{"updated": true}', encoding="utf-8")
        dst.write_text('{"updated": false}', encoding="utf-8")

        original_replace = os.replace
        calls = 0

        def flaky_replace(source, destination):
            nonlocal calls
            calls += 1
            if calls == 1:
                err = PermissionError("Access is denied")
                err.winerror = 5
                raise err
            original_replace(source, destination)

        monkeypatch.setattr(astrbot_config.os, "name", "nt")
        monkeypatch.setattr(astrbot_config.time, "sleep", lambda _delay: None)
        monkeypatch.setattr(os, "replace", flaky_replace)

        replace_config_file(src, dst)

        assert calls == 2
        assert dst.read_text(encoding="utf-8") == '{"updated": true}'
