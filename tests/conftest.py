from __future__ import annotations

from collections.abc import Callable as F, Iterator
from pathlib import Path
from time import monotonic, sleep

import pytest
from syncwave import Syncwave
from syncwave.io import io
from syncwave.watcher import watcher

ENCODING = "utf-8"


@pytest.fixture
def sw(tmp_path: Path) -> Iterator[Syncwave]:
    instance = Syncwave(root_path=tmp_path)
    try:
        yield instance
    finally:
        instance.close()


def wait_until(
    predicate: F[[], bool],
    *,
    timeout: float = 2.0,
    interval: float = 0.01,
) -> None:
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        if predicate():
            return
        sleep(interval)
    assert predicate()


def clear_self_write(path: Path) -> None:
    # Speed up file-sync tests without waiting out the 0.5s SELF_WRITE_WINDOW.
    handler = watcher._event_handler
    with handler._lock:
        handler._self_writes_ts.pop(path.resolve(), None)


def write_external(path: Path, text: str) -> None:
    # Flush any pending debounced write first, clear the self-write window, then write.
    io.flush(path)
    clear_self_write(path)
    io.write_json(path, text)
