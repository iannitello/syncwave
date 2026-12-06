from __future__ import annotations

from typing import Annotated, Any

import pytest
from syncwave import (
    DeadReferenceError,
    SyncDict,
    SyncList,
    SyncModel,
    SyncState,
    Syncwave,
)


def test_store_level_union_in_place_and_branch_switch(sw: Syncwave) -> None:
    # Default picks {} first (SyncDict), even though SyncList is listed first.
    store = sw.create_store(
        Annotated[SyncList[int] | SyncDict[str, int], "meta"],
        name="u",
    )
    assert isinstance(store, SyncDict)
    store["a"] = 1

    # Same branch updates existing live reference in place.
    sw["u"] = {"b": 2}
    assert store.sync_live
    assert store == {"b": 2}

    # Switching branch kills the old reference and creates a new live SyncList.
    sw["u"] = [10, 20]
    assert store.sync_state is SyncState.DEAD
    with pytest.raises(DeadReferenceError):
        store["c"] = 3

    list_ref = sw["u"]
    assert isinstance(list_ref, SyncList)
    assert list_ref.sync_live
    list_ref.append(30)
    assert sw["u"] == [10, 20, 30]


def test_union_between_reactive_and_plain(sw: Syncwave) -> None:
    sw.create_store(SyncList[int] | int, name="u", default=[1, 2])
    list_ref = sw["u"]
    assert isinstance(list_ref, SyncList)

    sw["u"] = 42
    assert list_ref.sync_state is SyncState.DEAD
    assert sw["u"] == 42

    sw["u"] = [7, 8]
    new_ref = sw["u"]
    assert isinstance(new_ref, SyncList)
    assert new_ref.sync_live

    # Union store initialized with a non-reactive default and nested Annotated union.
    nested_u = sw.create_store(
        Annotated[SyncList[int] | SyncDict[str, int], "inner"] | int,
        name="nested_u",
        default=5,
    )
    assert nested_u == 5
    sw["nested_u"] = [1, 2]
    assert isinstance(sw["nested_u"], SyncList)


def test_union_inside_collections(sw: Syncwave) -> None:
    d: Any = sw.create_store(
        SyncDict[str, SyncList[int] | SyncDict[str, int] | int],
        name="d",
    )
    d["x"] = [1, 2]
    x_list = d["x"]
    assert isinstance(x_list, SyncList)

    # Same branch -> updates in place.
    d["x"] = [3, 4]
    assert x_list.sync_live
    assert list(x_list) == [3, 4]

    # Different branch -> kills old ref.
    d["x"] = {"k": 9}
    assert x_list.sync_state is SyncState.DEAD
    x_dict = d["x"]
    assert isinstance(x_dict, SyncDict)

    # Store-level replacement updates existing keys and removes dropped ones.
    sw["d"] = {"x": {"k": 10}, "y": 5}
    assert x_dict.sync_live
    assert x_dict["k"] == 10
    assert d["y"] == 5

    sw["d"] = {}
    assert x_dict.sync_state is SyncState.DEAD

    # SyncList holding union items.
    items: Any = sw.create_store(
        SyncList[SyncList[int] | SyncDict[str, int] | int],
        name="items",
        default=[[1], {"a": 2}, 3],
    )
    slot0 = items[0]
    slot1 = items[1]
    assert isinstance(slot0, SyncList)
    assert isinstance(slot1, SyncDict)

    items[0] = [10, 20]
    assert slot0.sync_live
    assert list(slot0) == [10, 20]

    items[0] = {"z": 0}
    assert slot0.sync_state is SyncState.DEAD

    # Non-reactive to non-reactive replacement inside a union SyncList.
    items[2] = 99
    assert items[2] == 99

    sw["items"] = [{"z": 1}]
    assert slot1.sync_state is SyncState.DEAD

    # Equal-length and growing updates on a union SyncList.
    sw["items"] = [7]
    assert items[0] == 7
    sw["items"] = [{"z": 2}, [9, 10], 42]
    assert isinstance(items[1], SyncList)
    assert items[1].sync_live
    assert items[2] == 42

    # Seeded SyncDict of union items initializes reactive entries on create_store.
    seeded = sw.create_store(
        SyncDict[str, SyncList[int] | int],
        name="seeded_u_dict",
        default={"lst": [1, 2], "num": 3},
    )
    assert isinstance(seeded["lst"], SyncList)
    assert seeded["lst"].sync_live
    assert seeded["num"] == 3


def test_union_on_model_field_including_unvalidated_default(sw: Syncwave) -> None:
    class Flex(SyncModel):
        payload: SyncList[int] | SyncDict[str, int] | None = SyncList()
        optional: SyncList[int] | None = None

    flex = sw.create_store(Flex, name="flex")
    assert isinstance(flex.payload, SyncList)
    assert flex.optional is None
    list_ref = flex.payload
    assert list_ref.sync_live

    flex.payload = [1, 2]  # ty: ignore[invalid-assignment]
    assert list_ref.sync_live
    assert list(list_ref) == [1, 2]

    flex.payload = {"a": 1}  # ty: ignore[invalid-assignment]
    assert list_ref.sync_state is SyncState.DEAD
    dict_ref = flex.payload
    assert isinstance(dict_ref, SyncDict)
    assert dict_ref.sync_live

    flex.optional = [10]  # ty: ignore[invalid-assignment]
    assert isinstance(flex.optional, SyncList)
    assert flex.optional.sync_live

    # Store-level update exercises _update on union fields.
    sw["flex"] = {"payload": None, "optional": None}
    assert dict_ref.sync_state is SyncState.DEAD
    assert flex.payload is None
    assert flex.optional is None
