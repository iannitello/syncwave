from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from pydantic import Field
from syncwave import (
    DeadReferenceError,
    SyncDict,
    SyncList,
    SyncModel,
    SyncSet,
    Syncwave,
)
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


def test_concurrent_delete_during_file_change(tmp_path: Path) -> None:
    with Syncwave(root_path=tmp_path) as sw:
        on_file_change = sw._Syncwave__on_file_change  # ty: ignore[missing-attribute]
        stores = sw._Syncwave__stores  # ty: ignore[missing-attribute]

        for i in range(30):
            name = f"s_{i}"
            sw.create_store(SyncList[int], name=name, default=[i])
            store_info = stores[name][1]

            # Race a file-change callback against store deletion (both missing and
            # malformed file paths).
            if i % 2 == 0:
                store_info.path.unlink(missing_ok=True)
            else:
                store_info.path.write_text("{bad json", encoding=io.ENCODING)

            with ThreadPoolExecutor(max_workers=2) as pool:
                f_cb = pool.submit(on_file_change, store_info)
                f_del = pool.submit(sw.__delitem__, name)
                f_cb.result()
                f_del.result()

            assert name not in sw

        # Stale StoreInfo callback must not overwrite a recreated store with same name.
        sw.create_store(SyncList[int], name="reused", default=[1])
        old_info = stores["reused"][1]
        del sw["reused"]
        recreated = sw.create_store(SyncList[int], name="reused", default=[99])
        on_file_change(old_info)
        assert list(recreated) == [99]


def test_concurrent_model_reads_during_update_and_kill(sw: Syncwave) -> None:
    class BranchA(SyncModel):
        kind: str = "a"
        items: SyncList[int] = SyncList()

    class BranchB(SyncModel):
        kind: str = "b"
        count: int = 0

    class Holder(SyncModel):
        branch: BranchA | BranchB = BranchA()
        nums: list[int] = Field(default_factory=lambda: [1, 2])

    holder = sw.create_store(Holder, name="holder")

    def updater() -> None:
        for i in range(40):
            if i % 2 == 0:
                holder.branch = BranchB(count=i)
            else:
                holder.branch = BranchA(items=SyncList([i]))
            holder.nums = [i, i + 1]
        del sw["holder"]

    def reader() -> None:
        while True:
            try:
                branch = holder.branch
                nums = holder.nums
            except DeadReferenceError:
                return
            assert isinstance(nums, list)
            assert isinstance(branch, (BranchA, BranchB))

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [
            pool.submit(updater),
            pool.submit(reader),
            pool.submit(reader),
            pool.submit(reader),
        ]
        for fut in futures:
            fut.result()
