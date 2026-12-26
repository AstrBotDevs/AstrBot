import asyncio
import os
import random
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any

import aiohttp
import boxlite
from shipyard import FileSystemComponent as ShipyardFileSystemComponent
from shipyard.python import PythonComponent as ShipyardPythonComponent
from shipyard.shell import ShellComponent as ShipyardShellComponent

from astrbot.api import logger

from ..olayer import FileSystemComponent, PythonComponent, ShellComponent
from .base import ComputerBooter
from .shipyard import ShipyardFileSystemWrapper, ShipyardShellWrapper


def _sandbox_relative_path(path: str) -> str:
    """Convert a sandbox path to the workspace-relative form the API expects."""
    normalized = path.replace("\\", "/")
    if not normalized.strip():
        raise ValueError("path must not be empty")
    posix_path = PurePosixPath(normalized)
    parts = list(posix_path.parts)
    if posix_path.is_absolute():
        parts = parts[1:]
        if (
            len(parts) >= 3
            and parts[0] == "home"
            and parts[1].startswith("ship_")
            and parts[2] == "workspace"
        ):
            parts = parts[3:]
        elif parts and parts[0] == "workspace":
            parts = parts[1:]
        else:
            raise ValueError(f"path is outside the sandbox workspace: {path}")
    elif parts and parts[0] == "workspace":
        parts = parts[1:]
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"invalid sandbox path: {path}")
    return PurePosixPath(*parts).as_posix()


class MockShipyardSandboxClient:
    def __init__(self, sb_url: str, session_id: str) -> None:
        self.sb_url = sb_url.rstrip("/")
        self.session_id = session_id

    async def _exec_operation(
        self,
        ship_id: str,
        operation_type: str,
        payload: dict[str, Any],
        session_id: str,
    ) -> dict[str, Any]:
        async with aiohttp.ClientSession() as session:
            headers = {"X-SESSION-ID": session_id}
            async with session.post(
                f"{self.sb_url}/{operation_type}",
                json=payload,
                headers=headers,
            ) as response:
                if response.status == 200:
                    return await response.json()
                else:
                    error_text = await response.text()
                    raise Exception(
                        f"Failed to exec operation: {response.status} {error_text}"
                    )

    async def upload_file(self, path: str, remote_path: str) -> dict:
        """Upload a file to the sandbox workspace."""
        url = f"{self.sb_url}/upload"
        try:
            target_path = _sandbox_relative_path(remote_path)
        except ValueError as exc:
            return {
                "success": False,
                "error": str(exc),
                "message": "File upload failed",
            }

        try:
            # Read file content
            with open(path, "rb") as f:
                file_content = f.read()

            # Create multipart form data
            data = aiohttp.FormData()
            data.add_field(
                "file",
                file_content,
                filename=target_path.split("/")[-1] or "file",
                content_type="application/octet-stream",
            )
            data.add_field("file_path", target_path)

            timeout = aiohttp.ClientTimeout(total=120)  # 2 minutes for file upload
            headers = {"X-SESSION-ID": self.session_id}

            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(url, data=data, headers=headers) as response:
                    if response.status == 200:
                        logger.info(
                            "[Computer] File uploaded to Boxlite sandbox: %s",
                            target_path,
                        )
                        return {
                            "success": True,
                            "message": "File uploaded successfully",
                            "file_path": target_path,
                        }
                    else:
                        error_text = await response.text()
                        return {
                            "success": False,
                            "error": f"Server returned {response.status}: {error_text}",
                            "message": "File upload failed",
                        }

        except aiohttp.ClientError as e:
            logger.error(f"Failed to upload file: {e}")
            return {
                "success": False,
                "error": f"Connection error: {str(e)}",
                "message": "File upload failed",
            }
        except TimeoutError:
            return {
                "success": False,
                "error": "File upload timeout",
                "message": "File upload failed",
            }
        except FileNotFoundError:
            logger.error(f"File not found: {path}")
            return {
                "success": False,
                "error": f"File not found: {path}",
                "message": "File upload failed",
            }
        except Exception as e:
            logger.error(f"Unexpected error uploading file: {e}")
            return {
                "success": False,
                "error": f"Internal error: {str(e)}",
                "message": "File upload failed",
            }

    async def download_file(self, remote_path: str, local_path: str) -> None:
        """Download a file from the sandbox workspace.

        Args:
            remote_path: Sandbox path inside the workspace.
            local_path: Destination path on the host.

        Raises:
            RuntimeError: The sandbox returned a non-200 response or the transfer
                failed. The destination is replaced atomically only after the
                complete body has been written.
        """
        rel_path = _sandbox_relative_path(remote_path)
        target = Path(local_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        url = f"{self.sb_url}/download"
        headers = {"X-SESSION-ID": self.session_id}
        timeout = aiohttp.ClientTimeout(total=300)
        temp_path: Path | None = None

        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(
                    url, params={"file_path": rel_path}, headers=headers
                ) as response:
                    if response.status != 200:
                        detail = (await response.text())[:200]
                        raise RuntimeError(
                            f"Failed to download {remote_path}: "
                            f"HTTP {response.status} {detail}"
                        )
                    with tempfile.NamedTemporaryFile(
                        mode="wb",
                        dir=target.parent,
                        prefix=f".{target.name}.",
                        suffix=".part",
                        delete=False,
                    ) as f:
                        temp_path = Path(f.name)
                        async for chunk in response.content.iter_chunked(65536):
                            f.write(chunk)
            os.replace(temp_path, target)
            temp_path = None
        except aiohttp.ClientError as exc:
            raise RuntimeError(f"Failed to download {remote_path}: {exc}") from exc
        except TimeoutError as exc:
            raise RuntimeError(f"Download timed out for {remote_path}") from exc
        finally:
            if temp_path is not None:
                try:
                    temp_path.unlink()
                except OSError:
                    pass

    async def wait_healthy(self, ship_id: str, session_id: str) -> None:
        """Mock wait healthy"""
        loop = 60
        while loop > 0:
            try:
                logger.info(
                    f"Checking health for sandbox {ship_id} on {self.sb_url}..."
                )
                url = f"{self.sb_url}/health"
                async with aiohttp.ClientSession() as session:
                    async with session.get(url) as response:
                        if response.status == 200:
                            logger.info(f"Sandbox {ship_id} is healthy")
                return
            except Exception:
                await asyncio.sleep(1)
                loop -= 1


class BoxliteBooter(ComputerBooter):
    def __init__(self) -> None:
        self._closed = False

    async def boot(self, session_id: str) -> None:
        self._closed = False
        logger.info(
            f"Booting(Boxlite) for session: {session_id}, this may take a while..."
        )
        random_port = random.randint(20000, 30000)
        self.box = boxlite.SimpleBox(
            image="soulter/shipyard-ship",
            memory_mib=512,
            cpus=1,
            ports=[
                {
                    "host_port": random_port,
                    "guest_port": 8123,
                }
            ],
        )
        await self.box.start()
        logger.info(f"Boxlite booter started for session: {session_id}")
        self.mocked = MockShipyardSandboxClient(
            sb_url=f"http://127.0.0.1:{random_port}", session_id=session_id
        )
        self._python = ShipyardPythonComponent(
            client=self.mocked,  # type: ignore
            ship_id=self.box.id,
            session_id=session_id,
        )
        self._shell = ShipyardShellComponent(
            client=self.mocked,  # type: ignore
            ship_id=self.box.id,
            session_id=session_id,
        )
        # Boxlite talks to the same Shipyard exec API, so its results carry the
        # same `data` envelope; wrap the shell before handing it to the file
        # system wrapper (file search reuses the shell) and to callers.
        self._shell = ShipyardShellWrapper(self._shell)
        self._ship_fs = ShipyardFileSystemComponent(
            client=self.mocked,  # type: ignore
            ship_id=self.box.id,
            session_id=session_id,
        )
        self._fs = ShipyardFileSystemWrapper(
            _shipyard_fs=self._ship_fs, _shipyard_shell=self._shell
        )

        await self.mocked.wait_healthy(self.box.id, session_id)

    async def shutdown(self) -> None:
        self._closed = True
        logger.info(f"Shutting down Boxlite booter for ship: {self.box.id}")
        self.box.shutdown()
        logger.info(f"Boxlite booter for ship: {self.box.id} stopped")

    async def available(self) -> bool:
        """Check whether the Boxlite VM and its sandbox HTTP service are alive.

        Returns:
            True only when the VM reports running and /health returns 200.
            Transient probe errors propagate so get_booter does not tear down a
            live ephemeral workspace for a momentary health hiccup.

        Raises:
            Exception: The VM info probe or the HTTP health request failed
                before confirming the VM's state.
        """
        if getattr(self, "_closed", False):
            return False
        box = getattr(self, "box", None)
        mocked = getattr(self, "mocked", None)
        if box is None or mocked is None:
            return False
        info = await box.info()
        if isinstance(info, dict):
            status = str(info.get("status", "running")).lower()
            if status not in {"running", "started"} or not info.get("running", True):
                return False
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=5)
        ) as session:
            async with session.get(f"{mocked.sb_url}/health") as response:
                if response.status != 200:
                    return False
        return not getattr(self, "_closed", False) and getattr(self, "box", None) is box

    @property
    def fs(self) -> FileSystemComponent:
        return self._fs

    @property
    def python(self) -> PythonComponent:
        return self._python

    @property
    def shell(self) -> ShellComponent:
        return self._shell

    async def upload_file(self, path: str, file_name: str) -> dict:
        """Upload file to sandbox"""
        return await self.mocked.upload_file(path, file_name)

    async def download_file(self, remote_path: str, local_path: str) -> None:
        """Download a file from the sandbox workspace.

        Args:
            remote_path: Sandbox path inside the workspace.
            local_path: Destination path on the host.
        """
        await self.mocked.download_file(remote_path, local_path)
