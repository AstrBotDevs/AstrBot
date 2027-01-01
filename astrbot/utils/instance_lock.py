"""Coordinate Core startup and local maintenance across entry points."""

import os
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
        if legacy.exists() or (
            (root / ".astrbot").exists() and os.access(root, os.W_OK)
        ):
            locks.enter_context(FileLock(legacy, timeout=timeout))
        # Source and container installs may only have a writable data mount.
        data_dir = root / "data"
        data_dir.mkdir(exist_ok=True)
        locks.enter_context(FileLock(data_dir / "astrbot.lock", timeout=timeout))
        yield
