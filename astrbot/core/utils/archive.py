"""Shared ZIP validation, safe extraction, and rollback directory replacement."""

from __future__ import annotations

import errno
import os
import re
import shutil
import stat
import tempfile
import threading
import unicodedata
import uuid
import zipfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import NoReturn

from astrbot import logger

_CHUNK_SIZE = 64 * 1024
_MAX_PATH_LEN = 1024
_MAX_PATH_DEPTH = 64
DEFAULT_MAX_ENTRIES = 50_000
DEFAULT_MAX_FILE_BYTES = 256 * 1024 * 1024
DEFAULT_MAX_TOTAL_BYTES = 1024 * 1024 * 1024

_ALLOWED_COMPRESS_TYPES = frozenset({zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED})
_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_WIN_INVALID_CHARS = frozenset('<>:"|?*')
_WIN_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
    | {f"{p}{s}" for p in ("COM", "LPT") for s in "123456789\u00b9\u00b2\u00b3"}
)

_PATH_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS: dict[Path, threading.Lock] = {}


@contextmanager
def path_lock(path: Path) -> Iterator[None]:
    """Serialize mutations targeting the same resolved filesystem path."""
    with _PATH_LOCKS_GUARD:
        lock = _PATH_LOCKS.setdefault(path.resolve(), threading.Lock())
    with lock:
        yield


class RollbackError(RuntimeError):
    """Raised when both replacement and backup restoration fail."""


def _exists(path: Path) -> bool:
    return path.exists() or path.is_symlink()


def is_macos_metadata(norm: str) -> bool:
    """Return whether a normalized POSIX path is macOS Finder metadata."""
    return (
        not norm
        or norm == "__MACOSX"
        or norm.startswith("__MACOSX/")
        or norm.rsplit("/", 1)[-1] == ".DS_Store"
    )


def is_safe_path_component(part: str) -> bool:
    """Return whether a single path component is safe across POSIX and Windows."""
    return bool(
        part
        and part not in {".", ".."}
        and not any(ord(ch) < 32 or ch in _WIN_INVALID_CHARS for ch in part)
        and not part.endswith((" ", "."))
        and part.split(".", 1)[0].rstrip(" ").upper() not in _WIN_RESERVED_NAMES
    )


def normalize_zip_entry(member: zipfile.ZipInfo | str) -> str:
    """Validate and normalize a ZIP member into a portable relative POSIX path."""
    if isinstance(member, zipfile.ZipInfo):
        raw_name = member.filename
        orig_name = getattr(member, "orig_filename", raw_name)
        ftype = stat.S_IFMT(member.external_attr >> 16)
        if ftype and ftype not in (stat.S_IFREG, stat.S_IFDIR):
            raise ValueError(f"Unsupported archive entry type: {raw_name}")
    else:
        raw_name = orig_name = member

    if "\x00" in raw_name or "\x00" in orig_name or len(raw_name) > _MAX_PATH_LEN:
        raise ValueError(f"Unsafe archive path: {raw_name!r}")
    portable = raw_name.replace("\\", "/")
    if portable.startswith("/") or _WIN_DRIVE_RE.match(portable):
        raise ValueError(f"Archive path escapes root directory: {raw_name}")

    parts: list[str] = []
    for part in portable.split("/"):
        if not part or part == ".":
            continue
        if part == "..":
            raise ValueError(f"Archive path escapes root directory: {raw_name}")
        if not is_safe_path_component(part):
            raise ValueError(f"Unsafe or reserved archive path component: {raw_name}")
        parts.append(part)
        if len(parts) > _MAX_PATH_DEPTH:
            raise ValueError(f"Archive path exceeds maximum depth: {raw_name}")
    return "/".join(parts)


def _collision_key(path: str) -> str:
    return unicodedata.normalize("NFC", unicodedata.normalize("NFD", path).casefold())


def _check_compress_type(member: zipfile.ZipInfo) -> None:
    if member.compress_type not in _ALLOWED_COMPRESS_TYPES:
        raise ValueError(
            f"Unsupported archive compression method ({member.compress_type}): "
            f"{member.filename}"
        )


def read_zip_member_bytes(
    zf: zipfile.ZipFile,
    member: zipfile.ZipInfo,
    *,
    max_bytes: int,
    label: str | None = None,
) -> bytes:
    """Read a ZIP file member with a streaming uncompressed byte cap."""
    display = label or member.filename
    if member.is_dir():
        raise ValueError(f"{display} is a directory.")
    _check_compress_type(member)
    if member.file_size > max_bytes:
        raise ValueError(f"{display} exceeds size limit ({max_bytes} bytes).")

    chunks: list[bytes] = []
    total = 0
    with zf.open(member, "r") as src:
        while chunk := src.read(min(_CHUNK_SIZE, max_bytes - total + 1)):
            total += len(chunk)
            if total > max_bytes:
                raise ValueError(f"{display} exceeds size limit ({max_bytes} bytes).")
            chunks.append(chunk)
    return b"".join(chunks)


def safe_extract_zip(
    zf: zipfile.ZipFile,
    dest_dir: Path | None,
    *,
    entry_filter: Callable[[str], bool] | None = None,
    rename_root: tuple[str, str] | None = None,
    max_entries: int = DEFAULT_MAX_ENTRIES,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
) -> None:
    """Preflight-validate all ZIP entries and extract (or verify if dest_dir is None)."""
    members = zf.infolist()
    if len(members) > max_entries:
        raise ValueError(f"Archive contains too many entries ({len(members)}).")

    plan: list[tuple[zipfile.ZipInfo, tuple[str, ...], bool]] = []
    seen_files: set[str] = set()
    seen_dirs: dict[str, str] = {}
    declared_total = 0

    for member in members:
        norm = normalize_zip_entry(member)
        if not norm or (entry_filter is not None and not entry_filter(norm)):
            continue

        mapped = norm
        if rename_root is not None:
            old_root, new_root = rename_root
            if mapped == old_root or mapped.startswith(f"{old_root}/"):
                mapped = f"{new_root}{mapped[len(old_root) :]}"

        is_dir = member.is_dir() or member.filename.endswith(("/", "\\"))
        parts = tuple(mapped.split("/"))
        for idx in range(len(parts) if is_dir else len(parts) - 1):
            prefix = "/".join(parts[: idx + 1])
            prefix_key = _collision_key(prefix)
            if prefix_key in seen_files:
                raise ValueError(f"Archive file/directory conflict: {mapped}")
            if prefix_key in seen_dirs and seen_dirs[prefix_key] != prefix:
                raise ValueError(f"Case-conflicting archive directory: {mapped}")
            seen_dirs[prefix_key] = prefix

        if not is_dir:
            key = _collision_key(mapped)
            if key in seen_files or key in seen_dirs:
                raise ValueError(f"Duplicate or conflicting archive entry: {mapped}")
            _check_compress_type(member)
            if member.file_size > max_file_bytes:
                raise ValueError(f"Archive entry exceeds size limit: {member.filename}")
            declared_total += member.file_size
            if declared_total > max_total_bytes:
                raise ValueError("Archive total uncompressed size exceeds limit.")
            seen_files.add(key)

        plan.append((member, parts, is_dir))

    if dest_dir is not None and (dest_dir.is_symlink() or dest_dir.is_junction()):
        raise ValueError(f"Refusing to extract into symlink/junction: {dest_dir}")
    dest_root = dest_dir.resolve() if dest_dir is not None else None
    if dest_root is not None:
        dest_root.mkdir(parents=True, exist_ok=True)

    total_read = 0
    for member, rel_parts, is_dir in plan:
        target: Path | None = None
        if dest_root is not None:
            cur = dest_root
            for part in rel_parts:
                cur = cur / part
                if cur.is_symlink() or cur.is_junction():
                    raise ValueError(
                        f"Refusing to write through symlink/junction: {cur}"
                    )
            if not cur.resolve().is_relative_to(dest_root):
                raise ValueError(
                    f"Archive path escapes root directory: {member.filename}"
                )
            if is_dir:
                cur.mkdir(parents=True, exist_ok=True)
                continue
            cur.parent.mkdir(parents=True, exist_ok=True)
            target = cur
        elif is_dir:
            continue

        file_read = 0
        with (
            zf.open(member, "r") as src,
            open(target, "wb") if target is not None else nullcontext() as dst,
        ):
            while chunk := src.read(_CHUNK_SIZE):
                file_read += len(chunk)
                total_read += len(chunk)
                if file_read > max_file_bytes or total_read > max_total_bytes:
                    raise ValueError(
                        f"Archive exceeded size limit at: {member.filename}"
                    )
                if dst is not None:
                    dst.write(chunk)


def _has_rollback_error(exc: BaseException | None) -> bool:
    seen: set[int] = set()
    stack: list[BaseException | None] = [exc]
    while stack:
        cur = stack.pop()
        if cur is None or id(cur) in seen:
            continue
        if isinstance(cur, RollbackError):
            return True
        seen.add(id(cur))
        stack.extend((cur.__cause__, cur.__context__))
    return False


def _walk_tree(root: Path, *, unlock: bool = False) -> None:
    stack = [root]
    while stack:
        cur = stack.pop()
        if cur.is_junction():
            continue
        try:
            mode = os.lstat(cur).st_mode
        except OSError:
            continue
        if stat.S_ISLNK(mode):
            continue
        is_dir = stat.S_ISDIR(mode)
        if is_dir and cur.is_mount():
            raise OSError(f"Refusing to remove mount point: {cur}")
        if unlock:
            try:
                os.chmod(cur, mode | (stat.S_IRWXU if is_dir else stat.S_IWUSR))
            except OSError:
                pass
        if is_dir:
            try:
                with os.scandir(cur) as entries:
                    stack.extend(Path(entry.path) for entry in entries)
            except OSError:
                pass


def _force_rmtree(root: Path) -> None:
    """Remove a directory tree, unlocking read-only/unreadable entries on PermissionError."""
    _walk_tree(root)
    try:
        shutil.rmtree(root)
    except PermissionError:
        _walk_tree(root, unlock=True)
        shutil.rmtree(root)


def _remove_path(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        _force_rmtree(path)
    else:
        path.unlink(missing_ok=True)


def _raise_rollback_error(
    log_msg: str, err_msg: str, cause: BaseException, *args: object
) -> NoReturn:
    try:
        logger.critical(log_msg, *args)
    except BaseException:
        pass
    raise RollbackError(err_msg) from cause


@contextmanager
def staging_dir(
    parent: Path, prefix: str, *, backup_name: str = "backup"
) -> Iterator[tuple[Path, Path]]:
    """Create a same-filesystem staging dir kept only when backup rollback fails."""
    parent.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix=prefix, dir=parent)).resolve()
    keep = False
    try:
        yield root, root / backup_name
    except BaseException as exc:
        keep = _has_rollback_error(exc)
        raise
    finally:
        if not keep:
            try:
                if root.exists():
                    _force_rmtree(root)
            except OSError as exc:
                logger.warning("Failed to clean up staging directory %s: %s", root, exc)


def _publish_move(src: Path, dst: Path) -> bool:
    """Move ``src`` to ``dst`` (copy fallback on EXDEV); return True if ``src`` remains."""
    try:
        src.replace(dst)
        return False
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
    tmp_dst = dst.with_name(f".tmp-{uuid.uuid4().hex[:12]}")
    try:
        if src.is_symlink():
            os.symlink(os.readlink(src), tmp_dst)
        elif src.is_dir():
            shutil.copytree(src, tmp_dst, symlinks=True)
        else:
            shutil.copy2(src, tmp_dst)
        tmp_dst.replace(dst)
    except BaseException:
        try:
            _remove_path(tmp_dst)
        except OSError as cleanup_exc:
            logger.warning(
                "Failed to clean up incomplete copy %s: %s", tmp_dst, cleanup_exc
            )
        raise
    return True


@contextmanager
def replace_dir_with_rollback(
    staged_dir: Path,
    target_dir: Path,
    *,
    backup_dir: Path | None,
    label: str = "Directory",
) -> Iterator[None]:
    """Replace ``target_dir`` with ``staged_dir`` and roll back on any failure."""
    moved_existing = False
    installed = False
    if _exists(target_dir):
        if backup_dir is None:
            raise FileExistsError(f"{target_dir} already exists.")
        if _exists(backup_dir):
            raise FileExistsError(f"Backup path already exists: {backup_dir}")
        backup_dir.parent.mkdir(parents=True, exist_ok=True)
        backup_published = False
        try:
            if _publish_move(target_dir, backup_dir):
                backup_published = True
                _remove_path(target_dir)
            moved_existing = True
        except BaseException as exc:
            if backup_published:
                _raise_rollback_error(
                    "%s backup completed at %s but removing %s failed: %s",
                    f"{label} replacement failed while removing previous {label}; "
                    f"complete backup preserved at {backup_dir}",
                    exc,
                    label,
                    backup_dir,
                    target_dir,
                    exc,
                )
            raise

    try:
        target_dir.parent.mkdir(parents=True, exist_ok=True)
        needs_rm = _publish_move(staged_dir, target_dir)
        installed = True
        if needs_rm:
            _remove_path(staged_dir)
        yield
    except BaseException as apply_error:
        undo_error: BaseException | None = None
        if installed:
            try:
                if _exists(target_dir):
                    if _exists(staged_dir) or _publish_move(target_dir, staged_dir):
                        _remove_path(target_dir)
            except BaseException as exc:
                undo_error = exc
                try:
                    logger.warning(
                        "Failed to undo %s at %s: %s", label, target_dir, exc
                    )
                except BaseException:
                    pass

        if moved_existing and backup_dir is not None:
            rollback_error: BaseException | str | None = None
            try:
                if _exists(target_dir):
                    rollback_error = (
                        undo_error or "the target path reappeared before rollback"
                    )
                else:
                    needs_rm = _publish_move(backup_dir, target_dir)
                    moved_existing = False
                    if needs_rm:
                        _remove_path(backup_dir)
            except BaseException as exc:
                rollback_error = exc
            if moved_existing:
                _raise_rollback_error(
                    "%s replacement and rollback both failed. Previous %s at %s: %s",
                    f"{label} replacement failed and the previous {label} "
                    f"must be restored from {backup_dir}",
                    apply_error,
                    label,
                    label,
                    backup_dir,
                    rollback_error,
                )
        elif undo_error is not None:
            raise RuntimeError(
                f"{label} rollback failed while removing newly installed path "
                f"{target_dir}: {undo_error}"
            ) from apply_error
        raise
