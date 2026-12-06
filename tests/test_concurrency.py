from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from syncwave import SyncDict, SyncList, SyncModel, SyncSet, Syncwave
from syncwave.io import io


def test_concurrent_mutations_across_reactive_types(tmp_path: Path) -> None:
    class Counter(SyncModel):
        value: int = 0

    with Syncwave(root_path=tmp_path) as sw:
        d = sw.create_store(SyncDict[str, int], name="d")
        lst = sw.create_store(SyncList[int], name="l")
        st = sw.create_store(SyncSet[int], name="s")
        counter = sw.create_store(Counter, name="c")

        def worker(worker_id: int) -> None:
            for i in range(25):
                key = f"{worker_id}_{i}"
                d[key] = i
                _ = d[key]
                lst.append(worker_id * 100 + i)
                st.add(worker_id * 100 + i)
                counter.value = worker_id * 100 + i

        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = [pool.submit(worker, wid) for wid in range(4)]
            for fut in futures:
                fut.result()

        assert len(d) == 100
        assert len(lst) == 100
        assert len(st) == 100

    # After close(), every JSON file on disk must be valid and complete.
    assert len(json.loads((tmp_path / "d.json").read_text(encoding=io.ENCODING))) == 100
    assert len(json.loads((tmp_path / "l.json").read_text(encoding=io.ENCODING))) == 100
    assert len(json.loads((tmp_path / "s.json").read_text(encoding=io.ENCODING))) == 100
    assert "value" in json.loads((tmp_path / "c.json").read_text(encoding=io.ENCODING))


def test_concurrent_reads_and_store_replacements(sw: Syncwave) -> None:
    sw.create_store(list[int], name="nums", default=[0])

    def writer() -> None:
        for i in range(40):
            sw["nums"] = [i, i + 1]

    def reader() -> None:
        for _ in range(40):
            val = sw["nums"]
            assert isinstance(val, list)
            assert len(val) in (1, 2)

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(writer), pool.submit(reader), pool.submit(reader)]
        for fut in futures:
            fut.result()
