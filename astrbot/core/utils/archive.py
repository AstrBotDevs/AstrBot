"""Shared ZIP validation, safe extraction, and rollback directory replacement."""

from __future__ import annotations

import errno
import os
import re
import shutil
import stat
import tempfile
import threading
import uuid
import zipfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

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
    key = path.resolve()
    with _PATH_LOCKS_GUARD:
        lock = _PATH_LOCKS.setdefault(key, threading.Lock())
    with lock:
        yield


class RollbackError(RuntimeError):
    """Raised when both replacement and backup restoration fail."""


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
        if "\x00" in getattr(member, "orig_filename", raw_name):
            raise ValueError(f"Unsafe archive path: {raw_name!r}")
        ftype = stat.S_IFMT(member.external_attr >> 16)
        if ftype and ftype not in (stat.S_IFREG, stat.S_IFDIR):
            raise ValueError(f"Unsupported archive entry type: {raw_name}")
    else:
        raw_name = member

    if "\x00" in raw_name or len(raw_name) > _MAX_PATH_LEN:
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
        for idx in range(len(parts) - 1):
            parent = "/".join(parts[: idx + 1])
            parent_key = parent.casefold()
            if parent_key in seen_files:
                raise ValueError(f"Archive file/directory conflict: {mapped}")
            if parent_key in seen_dirs and seen_dirs[parent_key] != parent:
                raise ValueError(f"Case-conflicting archive directory: {mapped}")
            seen_dirs[parent_key] = parent

        key = mapped.casefold()
        if is_dir:
            if key in seen_files:
                raise ValueError(f"Archive file/directory conflict: {mapped}")
            if key in seen_dirs and seen_dirs[key] != mapped:
                raise ValueError(f"Case-conflicting archive directory: {mapped}")
            seen_dirs[key] = mapped
        else:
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
        with zf.open(member, "r") as src:
            dst = open(target, "wb") if target is not None else None
            try:
                while chunk := src.read(_CHUNK_SIZE):
                    file_read += len(chunk)
                    total_read += len(chunk)
                    if file_read > max_file_bytes or total_read > max_total_bytes:
                        raise ValueError(
                            f"Archive exceeded size limit at: {member.filename}"
                        )
                    if dst is not None:
                        dst.write(chunk)
            finally:
                if dst is not None:
                    dst.close()


def verify_zip_archive(
    zf: zipfile.ZipFile,
    *,
    max_entries: int = DEFAULT_MAX_ENTRIES,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
) -> None:
    """Validate archive structure, size bounds, and CRC32 without writing to disk."""
    safe_extract_zip(
        zf,
        None,
        max_entries=max_entries,
        max_file_bytes=max_file_bytes,
        max_total_bytes=max_total_bytes,
    )


def _has_rollback_error(
    exc: BaseException | None, seen: set[int] | None = None
) -> bool:
    if exc is None:
        return False
    seen = set() if seen is None else seen
    if id(exc) in seen:
        return False
    seen.add(id(exc))
    return (
        isinstance(exc, RollbackError)
        or _has_rollback_error(exc.__cause__, seen)
        or _has_rollback_error(exc.__context__, seen)
    )


def _force_rmtree(root: Path) -> None:
    """Remove a directory tree, unlocking read-only/unreadable entries on PermissionError."""
    try:
        shutil.rmtree(root)
        return
    except PermissionError:
        pass
    stack = [root]
    while stack:
        cur = stack.pop()
        try:
            mode = os.lstat(cur).st_mode
        except OSError:
            continue
        if stat.S_ISLNK(mode):
            continue
        is_dir = stat.S_ISDIR(mode)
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
    shutil.rmtree(root)


@contextmanager
def staging_dir(
    parent: Path,
    prefix: str,
    *,
    backup_name: str = "backup",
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
        if not keep and root.exists():
            try:
                _force_rmtree(root)
            except OSError as exc:
                logger.warning("Failed to clean up staging directory %s: %s", root, exc)


def _move_path(
    src: Path,
    dst: Path,
    *,
    on_published: Callable[[], None] | None = None,
) -> None:
    """Move ``src`` to ``dst``, falling back to copy+remove on EXDEV (e.g. OverlayFS)."""
    try:
        src.replace(dst)
        if on_published is not None:
            on_published()
        return
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
    tmp_dst = dst.with_name(f".{dst.name}.tmp-{uuid.uuid4().hex[:8]}")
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
            if tmp_dst.is_dir() and not tmp_dst.is_symlink():
                _force_rmtree(tmp_dst)
            elif tmp_dst.exists() or tmp_dst.is_symlink():
                tmp_dst.unlink(missing_ok=True)
        except OSError as cleanup_exc:
            logger.warning(
                "Failed to clean up incomplete copy %s: %s", tmp_dst, cleanup_exc
            )
        raise
    if on_published is not None:
        on_published()
    if src.is_dir() and not src.is_symlink():
        _force_rmtree(src)
    else:
        src.unlink()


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
    if target_dir.exists() or target_dir.is_symlink():
        if backup_dir is None:
            raise FileExistsError(f"{target_dir} already exists.")
        if backup_dir.exists() or backup_dir.is_symlink():
            raise FileExistsError(f"Backup path already exists: {backup_dir}")
        backup_dir.parent.mkdir(parents=True, exist_ok=True)
        backup_published = False

        def _mark_backup() -> None:
            nonlocal backup_published
            backup_published = True

        try:
            _move_path(target_dir, backup_dir, on_published=_mark_backup)
        except BaseException as exc:
            if backup_published:
                logger.critical(
                    "%s backup completed at %s but removing original %s failed: %s",
                    label,
                    backup_dir,
                    target_dir,
                    exc,
                )
                raise RollbackError(
                    f"{label} replacement failed while removing previous {label}; "
                    f"complete backup preserved at {backup_dir}"
                ) from exc
            raise
        moved_existing = True

    def _mark_installed() -> None:
        nonlocal installed
        installed = True

    try:
        target_dir.parent.mkdir(parents=True, exist_ok=True)
        _move_path(staged_dir, target_dir, on_published=_mark_installed)
        yield
    except BaseException as apply_error:
        undo_error: BaseException | None = None
        if installed:
            try:
                if target_dir.exists() or target_dir.is_symlink():
                    if not staged_dir.exists() and not staged_dir.is_symlink():
                        _move_path(target_dir, staged_dir)
                    elif target_dir.is_dir() and not target_dir.is_symlink():
                        _force_rmtree(target_dir)
                    else:
                        target_dir.unlink()
            except BaseException as exc:
                undo_error = exc
                logger.warning("Failed to undo %s at %s: %s", label, target_dir, exc)

        if moved_existing and backup_dir is not None:
            rollback_error: BaseException | str | None = None

            def _mark_restored() -> None:
                nonlocal moved_existing
                moved_existing = False

            try:
                if target_dir.exists() or target_dir.is_symlink():
                    rollback_error = (
                        undo_error or "the target path reappeared before rollback"
                    )
                else:
                    _move_path(backup_dir, target_dir, on_published=_mark_restored)
            except BaseException as exc:
                rollback_error = exc
            if moved_existing:
                logger.critical(
                    "%s replacement and rollback both failed. Previous %s at %s: %s",
                    label,
                    label,
                    backup_dir,
                    rollback_error,
                )
                raise RollbackError(
                    f"{label} replacement failed and the previous {label} "
                    f"must be restored from {backup_dir}"
                ) from apply_error
        elif undo_error is not None:
            raise RuntimeError(
                f"{label} rollback failed while removing newly installed path "
                f"{target_dir}: {undo_error}"
            ) from apply_error
        raise
