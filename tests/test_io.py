from __future__ import annotations

import json
import os
from pathlib import Path
from time import sleep

import pytest
from pydantic import BaseModel, Field, TypeAdapter, ValidationError
from syncwave import SyncList, Syncwave
from syncwave.io import io, self_write, void

from tests.conftest import ENCODING


class _UnserializableDefault(BaseModel):
    bad: object = Field(default_factory=object)


def test_read_json_matches_pending_and_flushed(sw: Syncwave) -> None:
    numbers = sw.create_store(SyncList[int], name="numbers")
    path = sw.root_path / "numbers.json"

    numbers.append(1)
    numbers.append(2)

    pending_text = io.read_json(path)
    assert json.loads(pending_text) == [1, 2]

    io.flush(path)
    flushed_text = io.read_json(path)
    assert flushed_text == pending_text
    assert path.read_text(encoding=ENCODING) == flushed_text


def test_write_json_cancels_pending_dump_and_writes_atomically(tmp_path: Path) -> None:
    path = tmp_path / "items.json"
    ta = TypeAdapter(list[int])
    io.init_json(path, ta, default=[1])

    # Schedule a debounced write, then override it with write_json before it fires.
    io.dump(path, [1, 2, 3], ta)
    io.write_json(path, "[99]")

    # Wait longer than DEBOUNCE_WINDOW to prove the cancelled timer never overwrites.
    sleep(io.DEBOUNCE_WINDOW * 3)
    assert json.loads(io.read_json(path)) == [99]
    assert json.loads(path.read_text(encoding=ENCODING)) == [99]


def test_write_json_does_not_mark_self_write(tmp_path: Path) -> None:
    path = tmp_path / "ext.json"
    ta = TypeAdapter(list[int])
    path.write_text("[]\n", encoding=ENCODING)

    io.clear_self_write(path)
    io.write_json(path, "[1, 2]")
    with io._lock:
        assert path not in io._checksum
    assert io.load(path, ta) == [1, 2]


def test_dump_debounces_and_flush_is_idempotent(tmp_path: Path) -> None:
    path = tmp_path / "nums.json"
    ta = TypeAdapter(list[int])
    io.init_json(path, ta, default=[])

    for i in range(5):
        io.dump(path, [i], ta)

    io.flush(path)
    assert json.loads(path.read_text(encoding=ENCODING)) == [4]

    # Calling flush again with nothing pending is a no-op.
    io.flush(path)
    assert json.loads(path.read_text(encoding=ENCODING)) == [4]


def test_load_reads_disk_without_cancelling_pending(tmp_path: Path) -> None:
    path = tmp_path / "data.json"
    ta_list = TypeAdapter(list[int])
    io.init_json(path, ta_list, default=[1, 2])

    # Unmodified disk bytes matching the last self-write return the sentinel.
    assert io.load(path, ta_list) is self_write

    # Clearing the checksum allows loading the same bytes from disk.
    io.clear_self_write(path)
    assert io.load(path, ta_list) == [1, 2]

    # Pending writes do not shadow disk reads, and reading disk does not cancel them.
    io.dump(path, [3, 4], ta_list)
    assert io.load(path, ta_list) == [1, 2]

    # Flushing records the new checksum, so load detects the self-write.
    io.flush(path)
    assert json.loads(path.read_text(encoding=ENCODING)) == [3, 4]
    assert io.load(path, ta_list) is self_write

    # A self-write echo while a newer write is pending must not cancel it.
    io.dump(path, [3, 4, 5], ta_list)
    assert io.load(path, ta_list) is self_write
    sleep(io.DEBOUNCE_WINDOW * 3)
    assert json.loads(path.read_text(encoding=ENCODING)) == [3, 4, 5]

    # An external write changes the disk bytes and is loaded even with a pending write.
    io.dump(path, [7, 8], ta_list)
    path.write_text("[5, 6]\n", encoding=ENCODING)
    assert io.load(path, ta_list) == [5, 6]
    io.flush(path)


def test_remove_file_cancels_pending_and_rejects_dir(tmp_path: Path) -> None:
    path = tmp_path / "temp.json"
    ta = TypeAdapter(list[int])
    io.init_json(path, ta, default=[1])

    io.dump(path, [1, 2], ta)
    io.remove_file(path)
    sleep(io.DEBOUNCE_WINDOW * 3)
    assert not path.exists()

    # Removing an already-missing file succeeds.
    io.remove_file(path)

    # Removing a directory raises OSError.
    subdir = tmp_path / "subdir"
    subdir.mkdir()
    with pytest.raises(OSError, match="not a regular file"):
        io.remove_file(subdir)


def test_init_json_unlinks_new_file_when_no_default_fits(tmp_path: Path) -> None:
    path = tmp_path / "counter.json"
    ta = TypeAdapter(int)
    assert io.init_json(path, ta) is void
    assert not path.exists()

    # Existing empty file is preserved when no default fits.
    path.touch()
    assert io.init_json(path, ta) is void
    assert path.exists()


def test_deserialize_error_modes(tmp_path: Path) -> None:
    path = tmp_path / "bad.json"
    ta = TypeAdapter(list[int])

    path.write_text("{not valid json", encoding=ENCODING)
    with pytest.raises(ValueError, match="malformed JSON"):
        io.load(path, ta)

    path.write_text('{"a": 1}', encoding=ENCODING)
    with pytest.raises(ValueError, match="unexpected data type") as exc_info:
        io.load(path, ta)
    assert isinstance(exc_info.value.__cause__, ValidationError)

    path.write_text("{}", encoding=ENCODING)
    with pytest.raises(ValueError, match="cannot be serialized"):
        io.load(path, TypeAdapter(_UnserializableDefault))


def test_file_name_guard_and_path_helpers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    io.file_name_guard("valid_name-1.0")

    with pytest.raises(ValueError, match="path separators"):
        io.file_name_guard(f"sub{os.sep}name")

    with pytest.raises(ValueError, match=r"path separators|absolute path"):
        io.file_name_guard(str(tmp_path / "abs"))

    with pytest.raises(ValueError, match="not valid"):
        io.file_name_guard("a" * 300)

    monkeypatch.setenv("SYNCWAVE_TEST_DIR", str(tmp_path))
    assert io.sanitize_path("$SYNCWAVE_TEST_DIR/sub") == (tmp_path / "sub").resolve()

    # create_dir fails if path is an existing file.
    regular_file = tmp_path / "a_file"
    regular_file.touch()
    with pytest.raises(FileExistsError, match="not a directory"):
        io.create_dir(regular_file)

    # create_file fails if path is an existing directory.
    subdir = tmp_path / "a_dir"
    subdir.mkdir()
    with pytest.raises(FileExistsError, match="not a file"):
        io.create_file(subdir)
