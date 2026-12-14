from __future__ import annotations

import json
import shutil
from pathlib import Path
from time import sleep
from typing import Any

import pytest
from pydantic import TypeAdapter
from syncwave import (
    SyncDict,
    SyncList,
    SyncModel,
    SyncRoot,
    SyncState,
    Syncwave,
)
from syncwave.io import io

from tests.conftest import ENCODING, wait_until, write_external


def test_external_valid_edit_updates_plain_and_reactive_stores(sw: Syncwave) -> None:
    class Settings(SyncModel):
        volume: int = 5
        tags: SyncList[str] = SyncList()

    sw.create_store(list[int], name="plain", default=[1, 2])
    settings = sw.create_store(Settings, name="settings")
    tags_ref = settings.tags
    locale = sw.create_store(SyncRoot[str], name="locale", default="en-US")

    write_external(sw.root_path / "plain.json", "[10, 20, 30]")
    wait_until(lambda: sw["plain"] == [10, 20, 30])

    write_external(
        sw.root_path / "settings.json",
        json.dumps({"volume": 9, "tags": ["a", "b"]}),
    )
    wait_until(lambda: settings.volume == 9 and list(tags_ref) == ["a", "b"])
    assert tags_ref.sync_live

    write_external(sw.root_path / "locale.json", '"fr-CA"')
    wait_until(lambda: locale.root == "fr-CA")


def test_external_edit_on_union_kills_old_branch_reference(sw: Syncwave) -> None:
    ref = sw.create_store(SyncList[int] | SyncDict[str, int], name="u")
    assert isinstance(ref, SyncDict)

    write_external(sw.root_path / "u.json", "[1, 2, 3]")
    wait_until(lambda: ref.sync_state is SyncState.DEAD)
    assert isinstance(sw["u"], SyncList)
    assert list(sw["u"]) == [1, 2, 3]


def test_external_invalid_json_and_wrong_type_are_reverted(sw: Syncwave) -> None:
    nums = sw.create_store(SyncList[int], name="nums", default=[1, 2, 3])
    path = sw.root_path / "nums.json"

    # Malformed JSON is rejected and reverted on disk.
    write_external(path, "[1, 2, ")
    wait_until(lambda: _safe_json_loads(path) == [1, 2, 3])
    assert list(nums) == [1, 2, 3]

    # Valid JSON with wrong type is rejected and reverted on disk.
    write_external(path, '[1, "oops"]')
    wait_until(lambda: _safe_json_loads(path) == [1, 2, 3])
    assert list(nums) == [1, 2, 3]


def test_external_file_deletion_is_repaired(sw: Syncwave) -> None:
    nums = sw.create_store(SyncList[int], name="nums", default=[4, 5])
    path = sw.root_path / "nums.json"
    io.flush(path)

    path.unlink()
    wait_until(lambda: path.is_file() and _safe_json_loads(path) == [4, 5])
    assert list(nums) == [4, 5]


def test_external_dir_deletion_is_repaired_while_open_not_after_close(
    tmp_path: Path,
) -> None:
    store_dir = tmp_path / "stores"
    with Syncwave(root_path=store_dir) as sw:
        sw.create_store(SyncList[int], name="nums", default=[7, 8])
        path = store_dir / "nums.json"
        io.flush(path)

        shutil.rmtree(store_dir)
        wait_until(lambda: path.is_file() and _safe_json_loads(path) == [7, 8])

    # After close(), deleting the directory must NOT resurrect it.
    shutil.rmtree(store_dir)
    sleep(0.15)
    assert not store_dir.exists()


def test_external_edit_right_after_python_write_is_picked_up(sw: Syncwave) -> None:
    nums = sw.create_store(SyncList[int], name="nums", default=[1, 2])
    path = sw.root_path / "nums.json"

    nums.append(3)
    io.flush(path)

    # Write externally immediately after Syncwave's own write (no 500 ms blind window).
    path.write_text("[10, 20, 30]\n", encoding=ENCODING)
    wait_until(lambda: list(nums) == [10, 20, 30])


def test_rapid_consecutive_external_edits_are_both_processed(sw: Syncwave) -> None:
    nums = sw.create_store(SyncList[int], name="nums", default=[1])
    path = sw.root_path / "nums.json"

    write_external(path, "[10]")
    wait_until(lambda: list(nums) == [10])

    # Immediately perform another external edit well within the old 500 ms window.
    write_external(path, "[20]")
    wait_until(lambda: list(nums) == [20])

    write_external(path, "[30]")
    wait_until(lambda: list(nums) == [30])


def test_self_writes_do_not_trigger_spurious_reloads(
    sw: Syncwave, monkeypatch: pytest.MonkeyPatch
) -> None:
    nums = sw.create_store(SyncList[int], name="nums", default=[1, 2])
    path = sw.root_path / "nums.json"
    io.flush(path)

    deserialize_calls = 0
    real_deserialize = io._deserialize

    def spy_deserialize(b: bytes, ta: TypeAdapter[Any], path: Path) -> Any:
        nonlocal deserialize_calls
        deserialize_calls += 1
        return real_deserialize(b, ta, path)

    monkeypatch.setattr(io, "_deserialize", spy_deserialize)

    nums.append(3)
    nums.append(4)
    io.flush(path)

    # Wait past watcher debounce so the OS echo of our write is processed.
    sleep(0.25)
    assert deserialize_calls == 0

    # A no-op external save with identical bytes is also ignored.
    path.write_bytes(path.read_bytes())
    sleep(0.2)
    assert deserialize_calls == 0

    # A real external edit does deserialize and update the store.
    write_external(path, "[99]")
    wait_until(lambda: list(nums) == [99])
    assert deserialize_calls >= 1


def test_external_edit_reformats_to_canonical_json(sw: Syncwave) -> None:
    nums = sw.create_store(SyncList[int], name="nums", default=[1])
    path = sw.root_path / "nums.json"

    write_external(path, "[10,20,30]")
    wait_until(lambda: list(nums) == [10, 20, 30])
    wait_until(
        lambda: path.read_text(encoding=ENCODING) == "[\n  10,\n  20,\n  30\n]\n"
    )


def test_external_edit_during_pending_write_is_applied(
    sw: Syncwave, monkeypatch: pytest.MonkeyPatch
) -> None:
    nums = sw.create_store(SyncList[int], name="nums", default=[1])
    path = sw.root_path / "nums.json"
    io.flush(path)

    # Stretch debounce so the Python mutation stays pending while the disk edit arrives.
    monkeypatch.setattr(io, "DEBOUNCE_WINDOW", 0.5)
    nums.append(2)

    path.write_text("[99]\n", encoding=ENCODING)
    wait_until(lambda: list(nums) == [99])
    io.flush(path)
    assert json.loads(path.read_text(encoding=ENCODING)) == [99]


def test_self_write_echo_does_not_drop_newer_pending_write(
    sw: Syncwave, monkeypatch: pytest.MonkeyPatch
) -> None:
    nums = sw.create_store(SyncList[int], name="nums", default=[1])
    path = sw.root_path / "nums.json"

    # First write lands on disk; its OS echo arrives via watchdog shortly after.
    nums.append(2)
    io.flush(path)

    # Queue a newer Python write before the echo of `[1, 2]` finishes debouncing.
    monkeypatch.setattr(io, "DEBOUNCE_WINDOW", 0.2)
    nums.append(3)

    # Wait past both watchdog debounce and io debounce: `[1, 2, 3]` must reach disk.
    wait_until(lambda: _safe_json_loads(path) == [1, 2, 3])
    assert list(nums) == [1, 2, 3]


def test_file_deletion_right_after_python_write_is_repaired(sw: Syncwave) -> None:
    nums = sw.create_store(SyncList[int], name="nums", default=[4, 5])
    path = sw.root_path / "nums.json"

    nums.append(6)
    io.flush(path)

    # Delete immediately after the Python write without waiting out any blind window.
    path.unlink()
    wait_until(lambda: path.is_file() and _safe_json_loads(path) == [4, 5, 6])
    assert list(nums) == [4, 5, 6]


def test_closing_one_instance_preserves_other_instance_checksums(
    tmp_path: Path,
) -> None:
    dir1 = tmp_path / "sw1"
    dir2 = tmp_path / "sw2"

    sw1 = Syncwave(root_path=dir1)
    sw2 = Syncwave(root_path=dir2)
    try:
        sw1.create_store(SyncList[int], name="a", default=[1])
        sw2.create_store(SyncList[int], name="b", default=[2])
        path1 = (dir1 / "a.json").resolve()
        path2 = (dir2 / "b.json").resolve()

        sw1.close()
        with io._lock:
            assert path1 not in io._checksum
            assert path2 in io._checksum
    finally:
        sw1.close()
        sw2.close()


def test_watcher_guards(tmp_path: Path) -> None:
    from syncwave.watcher import watcher

    with pytest.raises(ValueError, match="not a file"):
        watcher.watch(tmp_path, lambda: None)

    # Unwatching a path that was never watched is a safe no-op.
    watcher.unwatch(tmp_path / "never_watched.json")


def test_watcher_ignores_read_only_events(sw: Syncwave) -> None:
    from syncwave.watcher import watcher
    from watchdog.events import (
        FileAttribEvent,
        FileClosedNoWriteEvent,
        FileOpenedEvent,
    )

    sw.create_store(SyncList[int], name="nums", default=[1, 2])
    path = sw.root_path / "nums.json"
    io.flush(path)

    handler = watcher._event_handler
    with handler._lock:
        if timer := handler._debounce_timers.pop(path, None):
            timer.cancel()

    for event_cls in (FileOpenedEvent, FileClosedNoWriteEvent, FileAttribEvent):
        handler.dispatch(event_cls(str(path)))
        assert path not in handler._debounce_timers


def _safe_json_loads(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding=ENCODING))
    except (FileNotFoundError, json.JSONDecodeError):
        return None
