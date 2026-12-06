from __future__ import annotations

import copy
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from syncwave import DeadReferenceError, SyncList, SyncModel, SyncState, Syncwave
from syncwave.io import io


def test_lazy_watcher_startup_in_fresh_process() -> None:
    code = (
        "import threading; import syncwave; "
        "assert not any('watchdog' in t.name.lower() or "
        "type(t).__name__ == 'Observer' for t in threading.enumerate()); "
        "from syncwave.watcher import watcher; "
        "assert not watcher._observer.is_alive()"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_root_path_creation_and_property(tmp_path: Path) -> None:
    target = tmp_path / "nested" / "stores"
    with Syncwave(root_path=str(target)) as sw:
        assert sw.root_path == target.resolve()
        assert target.is_dir()


def test_create_store_defaults_and_empty_fallback_order(sw: Syncwave) -> None:
    # Empty fallback order: {}, [], "", None.
    assert sw.create_store(dict[str, int] | list[int], name="d_or_l") == {}
    assert sw.create_store(list[int] | str, name="l_or_s") == []
    assert sw.create_store(str | None, name="s_or_n") == ""
    assert sw.create_store(int | None, name="i_or_n") is None

    # Explicit default is used when file does not exist.
    assert sw.create_store(int, name="counter", default=10) == 10
    assert json.loads(io.read_json(sw.root_path / "counter.json")) == 10

    # Missing required default raises ValueError and does not leave a file behind.
    with pytest.raises(ValueError, match="without a default"):
        sw.create_store(int, name="missing_default")
    assert not (sw.root_path / "missing_default.json").exists()


def test_create_store_existing_file_wins_over_default(tmp_path: Path) -> None:
    (tmp_path / "nums.json").write_text("[4, 5, 6]\n", encoding=io.ENCODING)
    with Syncwave(root_path=tmp_path) as sw:
        nums = sw.create_store(list[int], name="nums", default=[1, 2, 3])
        assert nums == [4, 5, 6]


def test_create_store_validation_errors(sw: Syncwave) -> None:
    sw.create_store(list[int], name="nums")

    with pytest.raises(ValueError, match="already exists"):
        sw.create_store(list[int], name="nums")

    with pytest.raises(TypeError, match="Expected a `str`"):
        sw.create_store(list[int], name=123)  # ty: ignore[invalid-argument-type]

    with pytest.raises(ValueError, match="cannot be empty"):
        sw.create_store(list[int], name="   ")

    with pytest.raises(ValueError, match="Default value"):
        sw.create_store(int, name="bad_default", default="not_an_int")

    with pytest.raises(ValueError, match="cannot be serialized"):
        sw.create_store(Any, name="unserializable_default", default=object())

    class CustomObj:
        pass

    with pytest.raises(TypeError, match="not supported by Pydantic"):
        sw.create_store(CustomObj, name="unsupported")


def test_startup_disk_errors(tmp_path: Path) -> None:
    (tmp_path / "broken.json").write_text("{bad json", encoding=io.ENCODING)
    (tmp_path / "wrong.json").write_text('{"a": 1}\n', encoding=io.ENCODING)

    with Syncwave(root_path=tmp_path) as sw:
        with pytest.raises(ValueError, match="malformed JSON"):
            sw.create_store(list[int], name="broken")

        with pytest.raises(ValueError, match="unexpected data type") as exc_info:
            sw.create_store(list[int], name="wrong")
        assert isinstance(exc_info.value.__cause__, ValidationError)


def test_dict_interface_and_deletion(sw: Syncwave) -> None:
    tags = sw.create_store(SyncList[str], name="tags")
    tags.append("python")
    sw.create_store(int, name="count", default=0)

    assert len(sw) == 2
    assert list(sw) == ["tags", "count"]
    assert "tags" in sw
    assert sw["count"] == 0

    sw["count"] = 42
    assert sw["count"] == 42
    assert json.loads(io.read_json(sw.root_path / "count.json")) == 42

    assert "tags" in str(sw)
    assert repr(sw).startswith("<Syncwave ")
    assert sw == sw
    assert (sw == {}) is False

    with pytest.raises(KeyError, match="does not exist"):
        _ = sw["missing"]

    with pytest.raises(KeyError, match="create_store"):
        sw["missing"] = [1, 2]

    with pytest.raises(KeyError, match="does not exist"):
        del sw["missing"]

    with pytest.raises(TypeError, match="cannot be copied"):
        copy.copy(sw)

    with pytest.raises(TypeError, match="cannot be copied"):
        copy.deepcopy(sw)

    with pytest.raises(TypeError):
        hash(sw)

    # Deleting a store removes its JSON file and kills live references.
    del sw["tags"]
    assert "tags" not in sw
    assert not (sw.root_path / "tags.json").exists()
    assert tags.sync_state is SyncState.DEAD
    with pytest.raises(DeadReferenceError):
        tags.append("nope")

    # Deleting a non-reactive store also removes its file cleanly.
    del sw["count"]
    assert "count" not in sw
    assert not (sw.root_path / "count.json").exists()


def test_close_flushes_preserves_files_and_persists_across_restarts(
    tmp_path: Path,
) -> None:
    class Config(SyncModel):
        theme: str = "light"

    with Syncwave(root_path=tmp_path) as sw1:
        nums = sw1.create_store(SyncList[int], name="nums")
        cfg = sw1.create_store(Config, name="cfg")
        nums.extend([1, 2, 3])
        cfg.theme = "dark"

    # Exiting context manager closes sw1, kills refs, and flushes without deleting.
    assert sw1.sync_state is SyncState.DEAD
    assert not sw1.sync_live
    assert repr(sw1) == "<Syncwave (dead)>"
    assert nums.sync_state is SyncState.DEAD
    assert cfg.sync_state is SyncState.DEAD

    # Idempotent close.
    sw1.close()

    # All operations on a closed Syncwave raise DeadReferenceError.
    with pytest.raises(DeadReferenceError):
        _ = sw1["nums"]
    with pytest.raises(DeadReferenceError):
        sw1["nums"] = []
    with pytest.raises(DeadReferenceError):
        del sw1["nums"]
    with pytest.raises(DeadReferenceError):
        len(sw1)
    with pytest.raises(DeadReferenceError):
        list(sw1)
    with pytest.raises(DeadReferenceError):
        sw1.create_store(int, name="x", default=0)
    with pytest.raises(DeadReferenceError):
        _ = sw1 == sw1
    with pytest.raises(DeadReferenceError), sw1:
        pass

    # Files are preserved on disk and reloaded cleanly by a new Syncwave instance.
    assert (tmp_path / "nums.json").is_file()
    assert (tmp_path / "cfg.json").is_file()
    with Syncwave(root_path=tmp_path) as sw2:
        assert list(sw2.create_store(SyncList[int], name="nums")) == [1, 2, 3]
        loaded_cfg = sw2.create_store(Config, name="cfg")
        assert loaded_cfg.theme == "dark"


def test_any_store_skips_validation(sw: Syncwave) -> None:
    sw.create_store(Any, name="anything")
    sw["anything"] = {"a": [1, "two", None, True]}
    assert sw["anything"] == {"a": [1, "two", None, True]}
    assert json.loads(io.read_json(sw.root_path / "anything.json")) == {
        "a": [1, "two", None, True]
    }
