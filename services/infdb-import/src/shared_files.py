"""Coordinate shared cache writers across importer processes and containers."""

import fcntl
import os
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def shared_file_lock(path: str | Path) -> Iterator[None]:
    """Keep the lock inode: unlinking it would let later writers bypass a waiter."""
    lock_path = Path(str(path) + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _nonempty_file(path: Path) -> bool:
    return path.is_file() and path.stat().st_size > 0


def cached_download(
    destination: str | Path,
    download: Callable[[Path], None],
    valid: Callable[[Path], bool] | None = None,
) -> str:
    """Recheck under the shared lock, then publish a completed file atomically."""
    destination = Path(destination)
    if valid is None:
        valid = _nonempty_file
    with shared_file_lock(destination):
        if destination.is_file() and valid(destination):
            return str(destination)
        with tempfile.TemporaryDirectory(prefix=".download-", dir=destination.parent) as directory:
            temporary = Path(directory) / destination.name
            download(temporary)
            if not temporary.is_file() or not valid(temporary):
                raise RuntimeError(f"Download did not produce a complete file: {destination.name}")
            os.replace(temporary, destination)
    return str(destination)
