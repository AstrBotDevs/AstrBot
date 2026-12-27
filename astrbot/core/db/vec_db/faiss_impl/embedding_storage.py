from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    import faiss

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
            import faiss
        except ImportError:
            raise ImportError(
                "faiss 未安装。请使用 'pip install faiss-cpu' 或 'pip install faiss-gpu' 安装。",
            )
        self.dimension = dimension
        self.path = path
        self.index = None
        if path and os.path.exists(path):
            self.index = self._read_index(path)
        else:
            if dimension <= 0:
                raise ValueError(
                    f"无效的嵌入向量维度: {dimension}。请检查该知识库使用的 Embedding "
                    "Provider 是否正确配置了 embedding_dimensions。",
                )
            base_index = faiss.IndexFlatL2(dimension)
            self.index = faiss.IndexIDMap(base_index)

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
    def _write_index(index: faiss.Index, path: str) -> None:
        """保存 Faiss 索引，兼容含非 ASCII 字符的 Windows 路径。"""
        import faiss

        dirname = os.path.dirname(path)
        if dirname:
            os.makedirs(dirname, exist_ok=True)

        if not _needs_bridge(path):
            faiss.write_index(index, path)
            return

        tmp = _make_temp_file("_faiss_write")
        try:
            faiss.write_index(index, tmp)
            shutil.move(tmp, path)
        finally:
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass

    async def insert(self, vector: np.ndarray, id: int) -> None:
        """插入向量"""
        assert self.index is not None, "FAISS index is not initialized."
        if vector.shape[0] != self.dimension:
            raise ValueError(
                f"向量维度不匹配, 期望: {self.dimension}, 实际: {vector.shape[0]}",
            )
        self.index.add_with_ids(vector.reshape(1, -1), np.array([id], dtype=np.int64))
        await self.save_index()

    async def insert_batch(self, vectors: np.ndarray, ids: list[int]) -> None:
        """批量插入向量"""
        assert self.index is not None, "FAISS index is not initialized."
        if len(vectors.shape) != 2:
            raise ValueError(
                f"向量必须是二维数组, 当前维度: {len(vectors.shape)}",
            )
        if vectors.shape[1] != self.dimension:
            raise ValueError(
                f"向量维度不匹配, 期望: {self.dimension}, 实际: {vectors.shape[1]}",
            )
        self.index.add_with_ids(vectors, np.array(ids, dtype=np.int64))
        await self.save_index()

    def get_vector(self, row_id: int) -> np.ndarray:
        """Read a copy of one stored embedding by external ID.

        Args:
            row_id: Existing SQLite and FAISS ID.

        Returns:
            The vector from the underlying flat index.

        Raises:
            ValueError: The ID is missing or duplicated.
        """
        import faiss

        positions = np.flatnonzero(faiss.vector_to_array(self.index.id_map) == row_id)
        if positions.size != 1:
            raise ValueError("文本块的向量索引缺失或重复")
        return self.index.index.reconstruct(int(positions[0]))

    @asynccontextmanager
    async def replace_vector(
        self, row_id: int, vector: np.ndarray, previous: np.ndarray
    ) -> AsyncIterator[None]:
        """Replace a vector under the caller's I/O lock and undo a failed commit.

        Args:
            row_id: Existing SQLite and FAISS ID.
            vector: New embedding for this row.
            previous: Vector read under the same lock before the edit.

        Raises:
            ValueError: The embedding does not fit the stored index.
        """
        if vector.shape != previous.shape:
            raise ValueError("向量化失败：返回向量维度与知识库索引不一致")
        ids = np.array([row_id], dtype=np.int64)

        def persist() -> None:
            if not self.path:
                return
            # Never truncate the live index on a failed or partial write.
            path = Path(self.path)
            with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
                staged = Path(tmp) / "index.faiss"
                self._write_index(self.index, str(staged))
                staged.replace(path)

        persisted = False
        self.index.remove_ids(ids)
        try:
            self.index.add_with_ids(vector.reshape(1, -1), ids)
            await asyncio.to_thread(persist)
            persisted = True
            yield
        except BaseException:
            self.index.remove_ids(ids)
            self.index.add_with_ids(previous.reshape(1, -1), ids)
            if persisted:
                await asyncio.to_thread(persist)
            raise

    async def search(self, vector: np.ndarray, k: int) -> tuple:
        """搜索向量

        接受 1D (d,) 或 2D (1, d) 向量，自动展平为 Faiss 期望的 (1, d)。
        """
        assert self.index is not None, "FAISS index is not initialized."
        vector = np.asarray(vector, dtype=np.float32).ravel()
        if vector.shape[0] != self.dimension:
            raise ValueError(
                f"向量维度不匹配, 期望: {self.dimension}, 实际: {vector.shape[0]}",
            )
        distances, indices = self.index.search(vector.reshape(1, -1), k)
        return distances, indices

    async def delete(self, ids: list[int]) -> None:
        """删除向量

        删除不存在的 ID 时 Faiss 会抛 RuntimeError。
        由于 remove_ids 为幂等操作，此处忽略该错误。
        """
        assert self.index is not None, "FAISS index is not initialized."
        try:
            self.index.remove_ids(np.array(ids, dtype=np.int64))
        except RuntimeError:
            # 幂等：删除已不存在的 ID，安全忽略
            pass
        await self.save_index()

    async def save_index(self) -> None:
        """保存索引（兼容含非 ASCII 字符的 Windows 路径）"""
        if self.index is None or not self.path:
            return
        self._write_index(self.index, self.path)
