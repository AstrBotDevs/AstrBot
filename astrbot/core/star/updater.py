import asyncio
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

import yaml

from astrbot.core import logger
from astrbot.core.repository import (
    GitCloneTimeoutError,
    GitHubRepository,
    GitUnavailableError,
    normalize_repository_url,
    parse_repository_url,
)
from astrbot.core.utils.archive import (
    is_macos_metadata,
    normalize_zip_entry,
    read_zip_member_bytes,
    replace_dir_with_rollback,
    safe_extract_zip,
    staging_dir,
)
from astrbot.core.utils.astrbot_path import (
    get_astrbot_plugin_path,
    get_astrbot_temp_path,
)
from astrbot.core.utils.io import ensure_dir, remove_dir

from ..zip_updater import _RepoZipUpdater
from .star import PLUGIN_METADATA_FILENAMES, StarMetadata

PLUGIN_METADATA_REQUIRED_FIELDS = ("name", "desc", "version", "author")
PLUGIN_METADATA_MAX_BYTES = 1024 * 1024
PLUGIN_REPOSITORY_TIMEOUT_SECONDS = 15
PLUGIN_GIT_CLONE_TIMEOUT_SECONDS = 180
PLUGIN_GIT_CLONE_KILL_TIMEOUT_SECONDS = 5

__all__ = ["PLUGIN_METADATA_FILENAMES"]


def _has_configured_git_ssh_command(
    git_executable: str,
    env: dict[str, str],
) -> bool:
    """Return whether Git defines a non-local ``core.sshCommand``.

    Args:
        git_executable: Resolved path to the ``git`` binary.
        env: Environment dictionary used for the Git invocation.

    Returns:
        True when system, global, or command/environment Git config defines a
        non-empty ``core.sshCommand``.
    """
    try:
        proc = subprocess.run(
            [
                git_executable,
                "config",
                "--show-scope",
                "--get-all",
                "core.sshCommand",
            ],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=2,
            check=False,
        )
        if proc.returncode == 129:
            proc = subprocess.run(
                [git_executable, "config", "--global", "--get", "core.sshCommand"],
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=2,
                check=False,
            )
            return proc.returncode == 0 and bool(proc.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        return False
    if proc.returncode != 0:
        return False
    effective_value = ""
    for line in proc.stdout.splitlines():
        scope, sep, value = line.partition("\t")
        if sep and scope in ("local", "worktree"):
            continue
        effective_value = value if sep else line
    return bool(effective_value.strip())


class _PluginUpdater(_RepoZipUpdater):
    """Install and update plugins from repository source archives."""

    def __init__(
        self,
        verify: str | bool | None = None,
    ) -> None:
        """Initialize the plugin updater.

        Args:
            verify: TLS certificate verification configuration for HTTPX.
        """
        super().__init__(verify=verify)
        self.plugin_store_path = get_astrbot_plugin_path()

    def get_plugin_store_path(self) -> str:
        return self.plugin_store_path

    async def _clone_repository(self, repo_url: str, target_path: str | Path) -> None:
        """Shallow-clone a remote Git repository without retaining Git metadata.

        Args:
            repo_url: Validated HTTP(S), SSH, or SCP-style Git locator.
            target_path: New directory that will receive the working tree.

        Raises:
            GitUnavailableError: If the Git executable is unavailable.
            GitCloneTimeoutError: If the clone exceeds its deadline.
            RuntimeError: If the clone fails.
        """
        git_executable = shutil.which("git")
        if not git_executable:
            raise GitUnavailableError(
                "安装此仓库需要 Git，但当前运行环境中未找到 git 命令。"
            )

        target = Path(target_path)
        if target.exists():
            raise RuntimeError(f"Git clone target already exists: {target}")
        target.parent.mkdir(parents=True, exist_ok=True)
        process_env = os.environ.copy()
        # Keep the clone non-interactive without breaking cached credentials or
        # explicit GIT_ASKPASS tokens for private repositories.
        # GIT_TERMINAL_PROMPT=0 silences git's terminal prompt, GCM_INTERACTIVE=never
        # prevents Git Credential Manager from popping a GUI login window while still
        # allowing cached credentials, and defaulting GIT_ASKPASS to the null device
        # only when unset blocks fallback to core.askPass / desktop SSH_ASKPASS dialogs.
        process_env["GIT_TERMINAL_PROMPT"] = "0"
        process_env["GCM_INTERACTIVE"] = "never"
        if not process_env.get("GIT_ASKPASS"):
            process_env["GIT_ASKPASS"] = os.devnull
        process_env["SSH_ASKPASS"] = os.devnull
        process_env["SSH_ASKPASS_REQUIRE"] = "never"
        if (
            not process_env.get("GIT_SSH_COMMAND")
            and not process_env.get("GIT_SSH")
            and not await asyncio.to_thread(
                _has_configured_git_ssh_command, git_executable, process_env
            )
        ):
            process_env["GIT_SSH_COMMAND"] = "ssh -oBatchMode=yes"
        process = await asyncio.create_subprocess_exec(
            git_executable,
            "clone",
            "--depth",
            "1",
            "--single-branch",
            "--no-tags",
            "--",
            repo_url,
            str(target),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=process_env,
            # Give the clone its own session/process group so the timeout path can take
            # down every helper it spawned in one signal. Windows ignores this and uses
            # `taskkill /T` instead.
            start_new_session=True,
        )
        try:
            _, stderr = await asyncio.wait_for(
                process.communicate(),
                timeout=PLUGIN_GIT_CLONE_TIMEOUT_SECONDS,
            )
        except TimeoutError as exc:
            # Take down the clone together with every helper it spawned. The clone leads
            # its own session on POSIX, so its pid is also its process group id. Windows
            # has no process group to signal, so `taskkill /T` has to walk the live tree
            # while the clone is still alive: once the parent exits, its helpers are
            # reparented and the tree can no longer be found. A nonzero exit code means
            # `taskkill` gave up on part of the tree, so the tree is not proven dead yet
            # and the single-process kill below is the only remaining guarantee.
            try:
                if sys.platform == "win32":
                    killer = await asyncio.create_subprocess_exec(
                        "taskkill",
                        "/T",
                        "/F",
                        "/PID",
                        str(process.pid),
                        stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.DEVNULL,
                    )
                    await asyncio.wait_for(
                        killer.wait(),
                        timeout=PLUGIN_GIT_CLONE_KILL_TIMEOUT_SECONDS,
                    )
                    if killer.returncode != 0:
                        raise RuntimeError(f"taskkill exited with {killer.returncode}")
                else:
                    # The group kill also takes down git-remote-https and whatever
                    # credential helper it started.
                    os.killpg(process.pid, signal.SIGKILL)
            except Exception:
                logger.warning(
                    "Failed to kill the git clone process tree; killing the clone "
                    "process only.",
                    exc_info=True,
                )
                try:
                    process.kill()
                except OSError:
                    pass
            # `wait()` completes only once the process exited and every inherited pipe
            # reached EOF, so a helper that survived the kill would keep it pending
            # forever. Bound it instead: the deadline is the reason this path exists.
            try:
                await asyncio.wait_for(
                    process.wait(),
                    timeout=PLUGIN_GIT_CLONE_KILL_TIMEOUT_SECONDS,
                )
            except TimeoutError:
                logger.warning(
                    "The timed-out git clone process %s did not exit within %ss.",
                    process.pid,
                    PLUGIN_GIT_CLONE_KILL_TIMEOUT_SECONDS,
                )
            # Removing the partial checkout is best effort: a helper that is still alive
            # can hold files in it, and a cleanup error must not replace the timeout the
            # caller has to see.
            try:
                if target.exists():
                    remove_dir(str(target))
            except OSError:
                logger.warning(
                    "Failed to remove the partial checkout at %s after the git clone "
                    "timed out.",
                    target,
                    exc_info=True,
                )
            raise GitCloneTimeoutError(
                f"Git clone timed out after {PLUGIN_GIT_CLONE_TIMEOUT_SECONDS}s."
            ) from exc

        if process.returncode != 0:
            if target.exists():
                remove_dir(str(target))
            detail = stderr.decode("utf-8", errors="replace").strip()[-2000:]
            raise RuntimeError(f"Git clone failed: {detail or 'unknown error'}")

        git_metadata = target / ".git"
        if git_metadata.exists():
            remove_dir(str(git_metadata))

    async def inspect_repository(
        self,
        repo_url: str,
        proxy: str = "",
    ) -> dict[str, object]:
        """Read and validate plugin metadata from a supported repository.

        Args:
            repo_url: Supported plugin repository URL.
            proxy: Optional URL-prefix mirror.

        Returns:
            Validated plugin identity and display metadata.

        Raises:
            ValueError: If the repository or its plugin metadata is invalid.
            httpx.HTTPError: If the repository provider cannot be reached.
        """
        try:
            normalized_url = normalize_repository_url(repo_url)
            repository = parse_repository_url(normalized_url)
        except ValueError as exc:
            raise ValueError("请输入有效的 Git 仓库地址。") from exc

        metadata: object | None = None
        if repository.transport == "git":
            temp_parent = Path(get_astrbot_temp_path()) / "repository-inspection"
            temp_parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            # A killed clone can still have files held by a surviving helper, and a
            # teardown error here would replace the reason the inspection failed.
            with tempfile.TemporaryDirectory(
                dir=temp_parent, ignore_cleanup_errors=True
            ) as temp_dir:
                checkout_path = Path(temp_dir) / repository.name
                await self._clone_repository(normalized_url, checkout_path)
                metadata = self.inspect_plugin_directory(checkout_path)["metadata"]
        else:
            source = GitHubRepository.parse(normalized_url)
            proxy = proxy.strip().removesuffix("/")
            async with self._create_httpx_client(
                timeout=PLUGIN_REPOSITORY_TIMEOUT_SECONDS
            ) as client:
                for filename in PLUGIN_METADATA_FILENAMES:
                    raw_url = source.raw_file_url(filename)
                    request_url = f"{proxy}/{raw_url}" if proxy else raw_url
                    async with client.stream("GET", request_url) as response:
                        if response.status_code != 200:
                            continue

                        content_length = response.headers.get("Content-Length")
                        if content_length:
                            try:
                                too_large = (
                                    int(content_length) > PLUGIN_METADATA_MAX_BYTES
                                )
                            except ValueError:
                                too_large = False
                            if too_large:
                                raise ValueError(f"{filename} 超过 1MB。")

                        metadata_bytes = bytearray()
                        async for chunk in response.aiter_bytes():
                            metadata_bytes.extend(chunk)
                            if len(metadata_bytes) > PLUGIN_METADATA_MAX_BYTES:
                                raise ValueError(f"{filename} 超过 1MB。")

                    try:
                        metadata_text = bytes(metadata_bytes).decode("utf-8")
                    except UnicodeDecodeError as exc:
                        raise ValueError(f"{filename} 必须使用 UTF-8 编码。") from exc
                    try:
                        metadata = yaml.safe_load(metadata_text)
                    except yaml.YAMLError as exc:
                        raise ValueError(f"{filename} 格式错误。") from exc
                    try:
                        self.validate_plugin_metadata(metadata, filename)
                    except ValueError as exc:
                        raise ValueError(f"插件校验失败：{exc!s}") from exc
                    break

        if metadata is None:
            raise ValueError("未在仓库根目录找到 metadata.yaml 或 metadata.yml。")
        normalized_metadata = dict(metadata) if isinstance(metadata, dict) else {}
        if "desc" not in normalized_metadata and "description" in normalized_metadata:
            normalized_metadata["desc"] = normalized_metadata["description"]
        return {
            "name": str(normalized_metadata.get("name") or ""),
            "display_name": normalized_metadata.get("display_name"),
            "desc": str(normalized_metadata.get("desc") or ""),
            "version": str(normalized_metadata.get("version") or ""),
            "author": normalized_metadata.get("author"),
            "repo": str(normalized_metadata.get("repo") or normalized_url),
            "astrbot_version": normalized_metadata.get("astrbot_version"),
        }

    async def install(
        self,
        repo_url: str,
        proxy="",
        download_url: str = "",
        *,
        target_dir: Path | None = None,
    ) -> str:
        """Download or clone a plugin into a new directory.

        Args:
            repo_url: Plugin repository URL.
            proxy: Optional proxy prefix for repository downloads.
            download_url: Optional archive URL to use instead of the repository.
            target_dir: Staging destination supplied by the plugin manager. Defaults
                to the repository directory under the plugin store.

        Returns:
            Path to the extracted or cloned plugin.

        Raises:
            Exception: If the destination exists or downloading or validation fails.
        """
        # A marketplace archive can be the only available source for a repair.
        if download_url and target_dir is not None:
            await self._download_file(download_url, f"{target_dir}.zip")
            self._extract_plugin_archive(f"{target_dir}.zip", str(target_dir))
            return str(target_dir)

        normalized_url = normalize_repository_url(repo_url)
        repository = parse_repository_url(normalized_url)
        repo_name = self._format_name(repository.name)
        plugin_path = str(target_dir or Path(self.plugin_store_path) / repo_name)
        if os.path.exists(plugin_path):
            raise Exception(f"安装失败：目录 {repo_name} 已存在。")
        if download_url:
            logger.info(f"Downloading plugin archive for {repo_name}: {download_url}")
            await self._download_file(download_url, plugin_path + ".zip")
        elif repository.transport == "git":
            try:
                await self._clone_repository(normalized_url, plugin_path)
                self.inspect_plugin_directory(plugin_path)
            except Exception:
                # A failed clean-up must not replace the error that describes why the
                # installation failed; a killed clone can still hold files here.
                try:
                    if os.path.exists(plugin_path):
                        remove_dir(plugin_path)
                except OSError:
                    logger.warning(
                        "Failed to remove the staging directory %s after a failed "
                        "clone.",
                        plugin_path,
                        exc_info=True,
                    )
                raise
            return plugin_path
        else:
            await self._download_repository(plugin_path, normalized_url, proxy)
        self._extract_plugin_archive(plugin_path + ".zip", plugin_path)

        return plugin_path

    async def update(
        self,
        plugin: StarMetadata,
        proxy="",
        download_url: str = "",
        repo_url: str = "",
    ) -> str:
        """Replace an installed plugin with a validated repository checkout.

        Args:
            plugin: Metadata for the installed plugin being replaced.
            proxy: Optional URL-prefix mirror for archive downloads.
            download_url: Optional direct plugin archive URL.
            repo_url: Repository locator selected by the update source.

        Returns:
            Path to the installed plugin directory.

        Raises:
            GitUnavailableError: If the selected source requires Git but Git is
                unavailable.
            Exception: If the update cannot be downloaded, validated, or applied.
        """
        repo_url = repo_url or plugin.repo

        if not repo_url and not download_url:
            raise Exception(
                f"Plugin {plugin.name} does not specify a repository URL or download URL."
            )

        if not plugin.root_dir_name:
            raise Exception(
                f"Plugin {plugin.name} does not specify a root directory name."
            )

        plugin_path = os.path.join(self.plugin_store_path, plugin.root_dir_name)

        logger.info(
            f"Updating plugin at path: {plugin_path}, repository URL: {repo_url}",
        )
        normalized_url = normalize_repository_url(repo_url) if repo_url else ""
        repository = parse_repository_url(normalized_url) if normalized_url else None
        use_git = not download_url and bool(
            repository and repository.transport == "git"
        )
        if download_url:
            logger.info(
                f"Downloading plugin update archive for {plugin.name}: {download_url}"
            )
            await self._download_file(download_url, plugin_path + ".zip")
        elif not use_git and normalized_url:
            await self._download_repository(plugin_path, normalized_url, proxy=proxy)

        ensure_dir(self.plugin_store_path)
        with staging_dir(
            Path(self.plugin_store_path),
            ".plugin-update-",
            backup_name="previous-plugin",
        ) as (staging_root, backup_plugin):
            staged_plugin = staging_root / ("checkout" if use_git else "plugin")
            if use_git:
                await self._clone_repository(normalized_url, staged_plugin)
                self.inspect_plugin_directory(staged_plugin)
            else:
                self._extract_plugin_archive(plugin_path + ".zip", str(staged_plugin))
            with replace_dir_with_rollback(
                staged_plugin,
                Path(plugin_path),
                backup_dir=backup_plugin,
                label=f"Plugin '{plugin.name}'",
            ):
                pass

        return plugin_path

    @classmethod
    def find_plugin_metadata_entry(cls, entries: list[str]) -> str | None:
        """Find AstrBot plugin metadata in archive entries.

        Args:
            entries: Zip archive member names.

        Returns:
            The original archive entry name for plugin metadata, or None.
        """
        update_dir = cls._resolve_archive_root_dir(entries)
        portable_update_dir = os.path.normpath(update_dir).replace("\\", "/")
        if portable_update_dir == ".":
            portable_update_dir = ""

        entries_by_portable_path = {}
        for entry in entries:
            portable_entry = os.path.normpath(entry).replace("\\", "/")
            if portable_entry in ("", "."):
                continue
            entries_by_portable_path[portable_entry] = entry

        metadata_candidates = (
            [
                f"{portable_update_dir}/{filename}"
                for filename in PLUGIN_METADATA_FILENAMES
            ]
            if portable_update_dir
            else list(PLUGIN_METADATA_FILENAMES)
        )
        for candidate in metadata_candidates:
            if candidate in entries_by_portable_path:
                return entries_by_portable_path[candidate]
        return None

    @staticmethod
    def validate_plugin_metadata(metadata: object, metadata_label: str) -> None:
        """Validate AstrBot plugin metadata content.

        Args:
            metadata: Parsed metadata YAML content.
            metadata_label: Metadata filename or archive entry for error messages.

        Raises:
            ValueError: If metadata is malformed or misses required fields.
        """
        if not isinstance(metadata, dict):
            raise ValueError(f"{metadata_label} 格式错误。")

        normalized_metadata = dict(metadata)
        if "desc" not in normalized_metadata and "description" in normalized_metadata:
            normalized_metadata["desc"] = normalized_metadata["description"]

        missing_fields = [
            field
            for field in PLUGIN_METADATA_REQUIRED_FIELDS
            if field not in normalized_metadata
        ]
        if missing_fields:
            raise ValueError(
                f"{metadata_label} 中缺少必需字段: {', '.join(missing_fields)}。"
            )

        invalid_fields = [
            field
            for field in PLUGIN_METADATA_REQUIRED_FIELDS
            if not isinstance(normalized_metadata[field], str)
            or not normalized_metadata[field].strip()
        ]
        if invalid_fields:
            raise ValueError(
                f"{metadata_label} 中字段 {', '.join(invalid_fields)} 必须是非空字符串。"
            )

    @classmethod
    def inspect_plugin_directory(cls, plugin_path: str | Path) -> dict[str, object]:
        """Inspect plugin metadata in a checked-out repository directory.

        Args:
            plugin_path: Repository working tree containing plugin metadata.

        Returns:
            Metadata filename and parsed plugin metadata.

        Raises:
            ValueError: If the directory is not a valid AstrBot plugin.
        """
        root = Path(plugin_path)
        for filename in PLUGIN_METADATA_FILENAMES:
            metadata_path = root / filename
            if not metadata_path.is_file():
                continue
            if metadata_path.stat().st_size > PLUGIN_METADATA_MAX_BYTES:
                raise ValueError(f"{filename} 超过 1MB。")
            try:
                metadata = yaml.safe_load(metadata_path.read_text(encoding="utf-8"))
            except UnicodeDecodeError as exc:
                raise ValueError(f"{filename} 必须使用 UTF-8 编码。") from exc
            except yaml.YAMLError as exc:
                raise ValueError(f"{filename} 格式错误。") from exc
            cls.validate_plugin_metadata(metadata, filename)
            return {"metadata_entry": filename, "metadata": metadata}
        raise ValueError("未在仓库根目录找到 metadata.yaml 或 metadata.yml。")

    @classmethod
    def inspect_plugin_archive(cls, zip_path: str) -> dict[str, object]:
        """Inspect plugin metadata in an AstrBot plugin archive.

        Args:
            zip_path: Path to the plugin archive.

        Returns:
            A dict containing the metadata entry and parsed metadata.

        Raises:
            ValueError: If the archive is not a valid AstrBot plugin.
        """
        try:
            with zipfile.ZipFile(zip_path, "r") as z:
                metadata_entry = cls.find_plugin_metadata_entry(z.namelist())
                if metadata_entry is None:
                    raise ValueError(
                        "压缩包不是合法的 AstrBot 插件：未找到 metadata.yaml 或 metadata.yml。"
                    )

                try:
                    members = [m for m in z.infolist() if m.filename == metadata_entry]
                    if len(members) != 1:
                        raise ValueError(f"{metadata_entry} 存在重复条目。")
                    normalize_zip_entry(members[0])
                    try:
                        raw_bytes = read_zip_member_bytes(
                            z,
                            members[0],
                            max_bytes=PLUGIN_METADATA_MAX_BYTES,
                            label=metadata_entry,
                        )
                    except ValueError as exc:
                        if "exceeds size limit" in str(exc):
                            raise ValueError(f"{metadata_entry} 超过 1MB。") from exc
                        raise
                    metadata = yaml.safe_load(raw_bytes.decode("utf-8"))
                except UnicodeDecodeError as exc:
                    raise ValueError(f"{metadata_entry} 必须使用 UTF-8 编码。") from exc
                except yaml.YAMLError as exc:
                    raise ValueError(f"{metadata_entry} 格式错误。") from exc

                cls.validate_plugin_metadata(metadata, metadata_entry)
                return {
                    "metadata_entry": metadata_entry,
                    "metadata": metadata,
                }
        except zipfile.BadZipFile as exc:
            raise ValueError("插件压缩包格式错误。") from exc

    @classmethod
    def validate_plugin_archive(cls, zip_path: str) -> str:
        """Validate that an archive contains a valid AstrBot plugin.

        Args:
            zip_path: Path to the plugin archive.

        Returns:
            The archive entry name of the plugin metadata file.

        Raises:
            ValueError: If the archive is not a valid AstrBot plugin.
        """
        inspection = cls.inspect_plugin_archive(zip_path)
        return str(inspection["metadata_entry"])

    def _extract_plugin_archive(self, zip_path: str, target_dir: str) -> None:
        """Extract a validated plugin archive and flatten its repository directory.

        Args:
            zip_path: Path to the downloaded plugin archive.
            target_dir: Directory that will receive the plugin files.

        Raises:
            ValueError: If the archive is not a valid plugin.
            OSError: If extraction or moving the extracted files fails.
            RuntimeError: If the target directory cannot be created.
        """
        self.validate_plugin_archive(zip_path)
        ensure_dir(target_dir)
        logger.info(f"Extracting archive: {zip_path}")
        with zipfile.ZipFile(zip_path, "r") as z:
            entries = z.namelist()
            update_dir = self._resolve_archive_root_dir(entries)
            root_parts = update_dir.replace("\\", "/").split("/")
            archive_root = root_parts[0]
            rename_root: tuple[str, str] | None = None
            match = re.fullmatch(r"(.+)-([0-9a-fA-F]{40})", archive_root)
            if match and all(
                name == archive_root or name.startswith(archive_root + "/")
                for name in entries
                if not is_macos_metadata(normalize_zip_entry(name))
            ):
                short_root = f"{match[1]}-{match[2][:8]}"
                rename_root = (archive_root, short_root)
                update_dir = str(Path(short_root).joinpath(*root_parts[1:]))

            safe_extract_zip(
                z,
                Path(target_dir),
                entry_filter=lambda n: not is_macos_metadata(n),
                rename_root=rename_root,
            )

        self._finalize_extracted_archive(zip_path, target_dir, update_dir)
