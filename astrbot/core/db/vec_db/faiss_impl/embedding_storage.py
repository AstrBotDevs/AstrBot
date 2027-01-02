from __future__ import annotations

import asyncio
import os
import shutil
import stat
import tempfile
import threading
import weakref
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np

from astrbot import logger

if TYPE_CHECKING:
    import faiss

_PATH_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS: dict[Path, threading.RLock] = {}
_PATH_VERSIONS: dict[Path, int] = {}
_NORMALIZED_DISK_STATES: dict[Path, tuple[int, int, int]] = {}
_PATH_ASYNC_LOCKS: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, dict[Path, asyncio.Lock]
] = weakref.WeakKeyDictionary()
_NORM_CHECK_BATCH_SIZE = 4096


def _normalize_vectors(vectors: np.ndarray) -> np.ndarray:
    """L2-normalize rows of a 2D embedding matrix without producing NaN.

    Args:
        vectors: A 2D array of embedding vectors, one vector per row.

    Returns:
        A contiguous float32 copy with unit-length rows. Rows whose norm is
        zero or non-finite are left unchanged.
    """
    arr = np.array(vectors, dtype=np.float32, copy=True, order="C")
    norms = np.linalg.norm(arr, axis=1, keepdims=True)
    valid = (norms > 0) & np.isfinite(norms)
    np.divide(arr, norms, out=arr, where=valid)
    return arr


# ── Faiss C++ fopen() 在 Windows 上使用 ANSI codepage ──
# Python 传给 Faiss 的路径是 UTF-8 字节，但 Windows fopen 期望 ANSI 编码，
# 导致含非 ASCII 字符的路径（如 C:\Users\中文用户名\...）被解读为乱码而失败。
# 本模块通过"纯 ASCII 临时文件桥接"规避此问题。


def _needs_bridge(path: str) -> bool:
    """判断是否需要 ASCII 临时文件桥接。"""
    return os.name == "nt" and not path.isascii()


def _safe_temp_dir() -> str:
    """返回保证纯 ASCII 且可写的临时目录，用于 Faiss I/O 桥接。

    优先级:
    1. %SystemRoot%\\Temp（Windows 系统临时目录）
    2. tempfile.gettempdir()（当其为纯 ASCII 时）
    3. 非 Windows 平台使用 tempfile.gettempdir()
    """
    if os.name == "nt":
        root = os.environ.get("SystemRoot", r"C:\Windows")
        temp_dir = os.path.join(root, "Temp")
        if (
            temp_dir.isascii()
            and os.path.isdir(temp_dir)
            and os.access(temp_dir, os.W_OK)
        ):
            return temp_dir

        tmp = tempfile.gettempdir()
        if tmp.isascii():
            return tmp

        raise OSError(
            "_safe_temp_dir: 无法找到可写的纯 ASCII 临时目录。"
            f" 检查过 SystemRoot\\Temp={temp_dir}, gettempdir={tmp}"
        )

    return tempfile.gettempdir()


def _make_temp_file(prefix: str) -> str:
    """创建用于 Faiss 桥接的临时文件，返回路径。"""
    safe_dir = _safe_temp_dir()
    fd, path = tempfile.mkstemp(prefix=f"{prefix}_", suffix=".faiss", dir=safe_dir)
    os.close(fd)
    return path


class EmbeddingStorage:
    def __init__(self, dimension: int, path: str | None = None) -> None:
        try:
            import faiss  # noqa: F401
        except ImportError:
            raise ImportError(
                "faiss 未安装。请使用 'pip install faiss-cpu' 或 'pip install faiss-gpu' 安装。",
            )
        self.dimension = dimension
        self.path = path
        self._resolved_path = Path(path).resolve(strict=False) if path else None
        if self._resolved_path is not None:
            with _PATH_LOCKS_GUARD:
                self._lock = _PATH_LOCKS.setdefault(
                    self._resolved_path, threading.RLock()
                )
        else:
            self._lock = threading.RLock()
        self._async_lock: asyncio.Lock | None = None
        self._async_lock_loop: asyncio.AbstractEventLoop | None = None
        self._last_disk_state: tuple[tuple[int, int, int] | None, int] = (None, 0)
        self._index: faiss.Index | None = None
        if dimension <= 0 and (
            self._resolved_path is None or not self._resolved_path.exists()
        ):
            raise ValueError(
                f"无效的嵌入向量维度: {dimension}。请检查该知识库使用的 Embedding "
                "Provider 是否正确配置了 embedding_dimensions。",
            )

    @property
    def index(self) -> faiss.Index | None:
        """Lazily load and return the underlying FAISS index."""
        if self._index is None:
            with self._lock:
                if self._index is None:
                    self._ensure_loaded_sync()
        return self._index

    @index.setter
    def index(self, value: faiss.Index | None) -> None:
        self._index = value

    async def initialize(self) -> None:
        """Load the index and migrate legacy vectors off the event loop."""
        await self._run_serialized(self._ensure_loaded_sync)

    def _ensure_loaded_sync(self) -> None:
        """Ensure the index is loaded and synchronized with disk state."""
        import faiss

        with self._lock:
            if self._index is not None:
                self._reload_if_changed_sync()
                return
            if self._resolved_path is not None and self._resolved_path.exists():
                disk_state = self._read_disk_state()
                loaded_index = self._read_index(str(self._resolved_path))
                self._index, migrated = self._normalize_loaded_index_sync(
                    loaded_index, disk_state[0]
                )
                self._last_disk_state = (
                    self._read_disk_state() if migrated else disk_state
                )
            else:
                if self.dimension <= 0:
                    raise ValueError(
                        f"无效的嵌入向量维度: {self.dimension}。请检查该知识库使用的 Embedding "
                        "Provider 是否正确配置了 embedding_dimensions。",
                    )
                base_index = faiss.IndexFlatL2(self.dimension)
                self._index = faiss.IndexIDMap(base_index)

    def _get_async_lock(self) -> asyncio.Lock:
        """Return the per-event-loop lock serializing async FAISS access.

        Returns:
            asyncio.Lock: Lock bound to the active event loop and shared across
                storages pointing at the same index path.
        """
        loop = asyncio.get_running_loop()
        if self._resolved_path is not None:
            with _PATH_LOCKS_GUARD:
                loop_locks = _PATH_ASYNC_LOCKS.setdefault(loop, {})
                return loop_locks.setdefault(self._resolved_path, asyncio.Lock())
        if self._async_lock is None or self._async_lock_loop is not loop:
            self._async_lock = asyncio.Lock()
            self._async_lock_loop = loop
        return self._async_lock

    def _read_disk_state(self) -> tuple[tuple[int, int, int] | None, int]:
        """Read the stat signature and process version for the configured index path.

        Returns:
            tuple[tuple[int, int, int] | None, int]: Stat tuple and version counter.
        """
        if self._resolved_path is None:
            return (None, 0)
        with _PATH_LOCKS_GUARD:
            version = _PATH_VERSIONS.get(self._resolved_path, 0)
        try:
            st = self._resolved_path.stat()
        except OSError:
            return (None, version)
        return ((st.st_mtime_ns, st.st_size, st.st_ino), version)

    def _normalize_loaded_index_sync(
        self,
        index: faiss.Index,
        disk_sig: tuple[int, int, int] | None = None,
    ) -> tuple[faiss.Index, bool]:
        """Migrate a legacy unnormalized IndexIDMap(IndexFlatL2) in bounded chunks.

        Must be called while holding ``self._lock``.

        Args:
            index: FAISS index loaded from disk.
            disk_sig: Stat signature ``(mtime_ns, size, ino)`` of the loaded file.

        Returns:
            A tuple ``(index, migrated)`` containing either the original index
            or a freshly rebuilt L2-normalized index, plus whether migration ran.
        """
        import faiss

        if index.ntotal == 0:
            return index, False
        if not (hasattr(index, "id_map") and hasattr(index, "index")):
            return index, False

        if self._resolved_path is not None and disk_sig is not None:
            with _PATH_LOCKS_GUARD:
                if _NORMALIZED_DISK_STATES.get(self._resolved_path) == disk_sig:
                    return index, False

        try:
            base = faiss.downcast_index(index.index)
        except Exception:
            base = index.index

        if not hasattr(base, "reconstruct_n"):
            logger.debug(
                "Skipping L2 normalization check for non-reconstructable FAISS index: %s",
                self._resolved_path or "<in-memory>",
            )
            return index, False

        needs_migration = False
        for start in range(0, index.ntotal, _NORM_CHECK_BATCH_SIZE):
            count = min(_NORM_CHECK_BATCH_SIZE, index.ntotal - start)
            batch = base.reconstruct_n(start, count)
            norms = np.linalg.norm(batch, axis=1)
            nonzero = (norms > 0) & np.isfinite(norms)
            if np.any(nonzero) and np.any(np.abs(norms[nonzero] - 1.0) > 1e-3):
                needs_migration = True
                break

        if not needs_migration:
            if self._resolved_path is not None and disk_sig is not None:
                with _PATH_LOCKS_GUARD:
                    _NORMALIZED_DISK_STATES[self._resolved_path] = disk_sig
            return index, False

        ids = faiss.vector_to_array(index.id_map).copy().astype(np.int64, copy=False)
        new_index = faiss.IndexIDMap(faiss.IndexFlatL2(index.d))
        for start in range(0, index.ntotal, _NORM_CHECK_BATCH_SIZE):
            count = min(_NORM_CHECK_BATCH_SIZE, index.ntotal - start)
            batch = base.reconstruct_n(start, count)
            new_index.add_with_ids(
                _normalize_vectors(batch), ids[start : start + count]
            )

        if self._resolved_path is not None:
            try:
                self._write_index(new_index, self._resolved_path)
                new_sig = self._read_disk_state()[0]
                with _PATH_LOCKS_GUARD:
                    _PATH_VERSIONS[self._resolved_path] = (
                        _PATH_VERSIONS.get(self._resolved_path, 0) + 1
                    )
                    if new_sig is not None:
                        _NORMALIZED_DISK_STATES[self._resolved_path] = new_sig
            except (OSError, RuntimeError) as exc:
                logger.warning(
                    "Failed to persist migrated L2-normalized FAISS index %s: %s",
                    self._resolved_path,
                    exc,
                )

        logger.info(
            "Migrated legacy FAISS index (%d vectors) to L2-normalized vectors: %s",
            index.ntotal,
            self._resolved_path or "<in-memory>",
        )
        return new_index, True

    def _reload_if_changed_sync(self) -> None:
        """Reload the FAISS index from disk if another writer updated it."""
        if self._resolved_path is None:
            return
        disk_state = self._read_disk_state()
        if disk_state != self._last_disk_state and disk_state[0] is not None:
            loaded_index = self._read_index(str(self._resolved_path))
            self._index, migrated = self._normalize_loaded_index_sync(
                loaded_index, disk_state[0]
            )
            self._last_disk_state = self._read_disk_state() if migrated else disk_state

    @staticmethod
    def _read_index(path: str) -> faiss.Index:
        """读取 Faiss 索引，兼容含非 ASCII 字符的 Windows 路径。"""
        import faiss

        try:
            return faiss.read_index(path)
        except RuntimeError:
            if not _needs_bridge(path):
                raise

        tmp = _make_temp_file("_faiss_read")
        try:
            shutil.copy2(path, tmp)
            return faiss.read_index(tmp)
        finally:
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass

    @staticmethod
    def _write_index(index: faiss.Index, path: str | Path) -> None:
        """Atomically persist a Faiss index, bridging non-ASCII Windows paths.

        Args:
            index: FAISS index object to serialize to disk.
            path: Destination index file path (symlinks are preserved).

        Raises:
            OSError: If writing, syncing, or replacing the index file fails.
            RuntimeError: If FAISS fails to serialize the index.
        """
        import faiss

        raw_path = Path(path)
        target_path = (
            raw_path.resolve(strict=False)
            if raw_path.is_symlink()
            else raw_path.absolute()
        )
        target_path.parent.mkdir(parents=True, exist_ok=True)

        existing_mode: int | None = None
        try:
            existing_mode = stat.S_IMODE(target_path.stat().st_mode)
        except OSError:
            pass

        sibling_fd, sibling_tmp_str = tempfile.mkstemp(
            prefix=".faiss_tmp_", suffix=".faiss", dir=target_path.parent
        )
        os.close(sibling_fd)
        sibling_tmp = Path(sibling_tmp_str)
        bridge_tmp: Path | None = None
        try:
            if not _needs_bridge(str(sibling_tmp)):
                faiss.write_index(index, str(sibling_tmp))
            else:
                bridge_tmp = Path(_make_temp_file("_faiss_write"))
                faiss.write_index(index, str(bridge_tmp))
                shutil.copy2(bridge_tmp, sibling_tmp)

            if existing_mode is not None:
                os.chmod(sibling_tmp, existing_mode)

            if hasattr(os, "getxattr") and hasattr(os, "setxattr"):
                with suppress(OSError):
                    acl = os.getxattr(target_path, "system.posix_acl_access")
                    os.setxattr(sibling_tmp, "system.posix_acl_access", acl)

            with sibling_tmp.open("r+b") as f:
                f.flush()
                os.fsync(f.fileno())

            os.replace(sibling_tmp, target_path)

            if hasattr(os, "O_DIRECTORY"):
                dir_fd: int | None = None
                try:
                    dir_fd = os.open(target_path.parent, os.O_RDONLY | os.O_DIRECTORY)
                except OSError:
                    dir_fd = None
                if dir_fd is not None:
                    try:
                        os.fsync(dir_fd)
                    finally:
                        os.close(dir_fd)
        finally:
            for tmp_path in (bridge_tmp, sibling_tmp):
                if tmp_path is not None:
                    tmp_path.unlink(missing_ok=True)

    def _save_index_sync(self) -> None:
        with self._lock:
            if self._index is None or not self.path:
                return
            self._write_index(self._index, self.path)
            if self._resolved_path is not None:
                disk_state = self._read_disk_state()
                with _PATH_LOCKS_GUARD:
                    _PATH_VERSIONS[self._resolved_path] = (
                        _PATH_VERSIONS.get(self._resolved_path, 0) + 1
                    )
                    if disk_state[0] is not None:
                        _NORMALIZED_DISK_STATES[self._resolved_path] = disk_state[0]
                self._last_disk_state = self._read_disk_state()

    def _insert_sync(self, vector: np.ndarray, id: int) -> None:
        with self._lock:
            self._ensure_loaded_sync()
            assert self._index is not None, "FAISS index is not initialized."
            arr = np.asarray(vector, dtype=np.float32)
            if arr.shape[0] != self.dimension:
                raise ValueError(
                    f"向量维度不匹配, 期望: {self.dimension}, 实际: {arr.shape[0]}",
                )
            normalized = _normalize_vectors(arr.reshape(1, -1))
            self._index.add_with_ids(normalized, np.array([id], dtype=np.int64))
            try:
                self._save_index_sync()
            except Exception:
                with suppress(RuntimeError):
                    self._index.remove_ids(np.array([id], dtype=np.int64))
                raise

    def _insert_batch_sync(self, vectors: np.ndarray, ids: list[int]) -> None:
        with self._lock:
            self._ensure_loaded_sync()
            assert self._index is not None, "FAISS index is not initialized."
            arr = np.asarray(vectors, dtype=np.float32)
            if len(arr.shape) != 2:
                raise ValueError(
                    f"向量必须是二维数组, 当前维度: {len(arr.shape)}",
                )
            if arr.shape[1] != self.dimension:
                raise ValueError(
                    f"向量维度不匹配, 期望: {self.dimension}, 实际: {arr.shape[1]}",
                )
            normalized = _normalize_vectors(arr)
            self._index.add_with_ids(normalized, np.array(ids, dtype=np.int64))
            try:
                self._save_index_sync()
            except Exception:
                with suppress(RuntimeError):
                    self._index.remove_ids(np.array(ids, dtype=np.int64))
                raise

    def _search_sync(self, vector: np.ndarray, k: int) -> tuple:
        with self._lock:
            self._ensure_loaded_sync()
            assert self._index is not None, "FAISS index is not initialized."
            flat = np.asarray(vector, dtype=np.float32).ravel()
            if flat.shape[0] != self.dimension:
                raise ValueError(
                    f"向量维度不匹配, 期望: {self.dimension}, 实际: {flat.shape[0]}",
                )
            normalized = _normalize_vectors(flat.reshape(1, -1))
            return self._index.search(normalized, k)

    def _delete_sync(self, ids: list[int]) -> None:
        with self._lock:
            self._ensure_loaded_sync()
            assert self._index is not None, "FAISS index is not initialized."
            try:
                self._index.remove_ids(np.array(ids, dtype=np.int64))
            except RuntimeError:
                # Idempotent: ignore missing IDs when removing from FAISS.
                pass
            try:
                self._save_index_sync()
            except Exception:
                if self._resolved_path is not None and self._resolved_path.exists():
                    try:
                        self._index = self._read_index(str(self._resolved_path))
                        self._last_disk_state = self._read_disk_state()
                    except Exception as reload_exc:
                        logger.warning(
                            "Failed to reload FAISS index after delete save error %s: %s",
                            self._resolved_path,
                            reload_exc,
                        )
                raise

    async def _run_serialized(self, fn, *args):
        """Serialize a FAISS worker call and wait for it on cancellation.

        Args:
            fn: Synchronous helper method to run in a worker thread.
            *args: Positional arguments forwarded to ``fn``.

        Returns:
            The return value of ``fn(*args)``.
        """
        async with self._get_async_lock():
            worker = asyncio.create_task(asyncio.to_thread(fn, *args))
            try:
                return await asyncio.shield(worker)
            except asyncio.CancelledError:
                with suppress(Exception):
                    await worker
                raise

    async def insert(self, vector: np.ndarray, id: int) -> None:
        """插入向量"""
        await self._run_serialized(self._insert_sync, vector, id)

    async def insert_batch(self, vectors: np.ndarray, ids: list[int]) -> None:
        """批量插入向量"""
        await self._run_serialized(self._insert_batch_sync, vectors, ids)

    def _get_vector_sync(self, row_id: int) -> np.ndarray:
        import faiss

        with self._lock:
            self._ensure_loaded_sync()
            assert self._index is not None, "FAISS index is not initialized."
            positions = np.flatnonzero(
                faiss.vector_to_array(self._index.id_map) == row_id
            )
            if positions.size != 1:
                raise ValueError("文本块的向量索引缺失或重复")
            return self._index.index.reconstruct(int(positions[0]))

    def _replace_vector_sync(
        self, row_id: int, vector: np.ndarray, restoring: bool
    ) -> None:
        with self._lock:
            current = self._get_vector_sync(row_id)
            assert self._index is not None, "FAISS index is not initialized."
            if vector.shape != current.shape or not np.isfinite(vector).all():
                raise ValueError("向量化失败：返回向量无效或维度与知识库索引不一致")
            # Restore a snapshot exactly, but migrate undo records created before
            # embeddings were normalized on insert.
            replacement = vector.reshape(1, -1)
            if not restoring or abs(np.linalg.norm(vector) - 1.0) > 1e-3:
                replacement = _normalize_vectors(replacement)
            if np.array_equal(current, replacement[0]):
                return

            ids = np.array([row_id], dtype=np.int64)
            self._index.remove_ids(ids)
            try:
                self._index.add_with_ids(replacement, ids)
                self._save_index_sync()
            except Exception:
                self._index.remove_ids(ids)
                self._index.add_with_ids(current.reshape(1, -1), ids)
                raise

    async def get_vector(self, row_id: int) -> np.ndarray:
        """Read the stored vector for an edit under the index locks.

        Args:
            row_id: SQLite row ID shared with FAISS.

        Returns:
            A copy of the current embedding.

        Raises:
            ValueError: The ID is missing or duplicated.
        """
        return await self._run_serialized(self._get_vector_sync, row_id)

    async def replace_vector(
        self, row_id: int, vector: np.ndarray, *, restoring: bool = False
    ) -> None:
        """Replace one embedding without changing its external ID.

        Args:
            row_id: SQLite row ID shared with FAISS.
            vector: New embedding or a journaled snapshot.
            restoring: Restore the vector for the last committed document text.

        Raises:
            ValueError: The ID or embedding is invalid.
        """
        await self._run_serialized(self._replace_vector_sync, row_id, vector, restoring)

    async def search(self, vector: np.ndarray, k: int) -> tuple:
        """搜索向量

        接受 1D (d,) 或 2D (1, d) 向量，自动展平为 Faiss 期望的 (1, d)。
        """
        return await self._run_serialized(self._search_sync, vector, k)

    async def delete(self, ids: list[int]) -> None:
        """删除向量

        删除不存在的 ID 时 Faiss 会抛 RuntimeError。
        由于 remove_ids 为幂等操作，此处忽略该错误。
        """
        await self._run_serialized(self._delete_sync, ids)

    async def save_index(self) -> None:
        """保存索引（兼容含非 ASCII 字符的 Windows 路径）"""
        await self._run_serialized(self._save_index_sync)
