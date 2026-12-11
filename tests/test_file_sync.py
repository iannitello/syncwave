from __future__ import annotations

import json
import shutil
from pathlib import Path
from time import sleep

import pytest
from syncwave import (
    SyncDict,
    SyncList,
    SyncModel,
    SyncRoot,
    SyncState,
    Syncwave,
)
from syncwave.io import io

from tests.conftest import ENCODING, clear_self_write, wait_until, write_external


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
    clear_self_write(path)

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
        clear_self_write(path)

        shutil.rmtree(store_dir)
        wait_until(lambda: path.is_file() and _safe_json_loads(path) == [7, 8])

    # After close(), deleting the directory must NOT resurrect it.
    shutil.rmtree(store_dir)
    sleep(0.15)
    assert not store_dir.exists()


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
    clear_self_write(path)

    handler = watcher._event_handler
    for event_cls in (FileOpenedEvent, FileClosedNoWriteEvent, FileAttribEvent):
        handler.dispatch(event_cls(str(path)))
        assert path not in handler._debounce_timers


def _safe_json_loads(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding=ENCODING))
    except (FileNotFoundError, json.JSONDecodeError):
        return None
