"""Coordinate Core startup and local maintenance across entry points."""

from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path

from filelock import FileLock


@contextmanager
def instance_lock(root: Path, *, timeout: float) -> Iterator[None]:
    """Exclude other users of the same instance while running or editing it.

    Args:
        root: Selected Core root containing the data directory.
        timeout: Seconds to wait for each lock. Zero fails immediately.

    Raises:
        filelock.Timeout: Another process holds the instance.
    """
    with ExitStack() as locks:
        # Keep coordinating with existing Python CLI installations and init.
        legacy = root / "astrbot.lock"
        if (root / ".astrbot").exists() or legacy.exists():
            locks.enter_context(FileLock(legacy, timeout=timeout))
        # Source and container installs may only have a writable data mount.
        locks.enter_context(FileLock(root / "data" / "astrbot.lock", timeout=timeout))
        yield
