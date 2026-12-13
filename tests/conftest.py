from __future__ import annotations

from collections.abc import Callable as F, Iterator
from pathlib import Path
from time import monotonic, sleep

import pytest
from syncwave import Syncwave
from syncwave.io import io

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


def write_external(path: Path, text: str) -> None:
    # Flush any pending debounced write first, then write externally.
    io.flush(path)
    io.write_json(path, text)
