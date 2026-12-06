from __future__ import annotations

import copy
from dataclasses import field
from typing import Any

import pytest
from pydantic import BaseModel
from syncwave import (
    DeadReferenceError,
    Reactive,
    SyncCollection,
    SyncDict,
    SyncList,
    SyncModel,
    SyncRoot,
    SyncSet,
    SyncState,
    Syncwave,
    sync_dataclass,
)


def test_plain_values_are_copied_on_read_and_write(sw: Syncwave) -> None:
    initial = [1, 2, 3]
    numbers = sw.create_store(list[int], name="numbers", default=initial)
    initial.append(99)
    numbers.append(100)
    sw["numbers"].append(101)
    assert sw["numbers"] == [1, 2, 3]

    replacement = [7, 8]
    sw["numbers"] = replacement
    replacement.append(9)
    assert sw["numbers"] == [7, 8]


def test_non_reactive_leaves_inside_reactive_containers_are_copied(
    sw: Syncwave,
) -> None:
    store = sw.create_store(SyncDict[str, list[int]], name="store")
    original = [1, 2]
    store["a"] = original
    original.append(3)
    store["a"].append(4)
    assert store["a"] == [1, 2]


def test_inert_objects_stay_inert_when_inserted(sw: Syncwave) -> None:
    inert = SyncList([1, 2, 3])
    assert inert.sync_state is SyncState.INERT
    assert not inert.sync_live

    live = sw.create_store(SyncList[int], name="nums")
    sw["nums"] = inert
    inert.append(4)

    assert inert == [1, 2, 3, 4]
    assert inert.sync_state is SyncState.INERT
    assert live == [1, 2, 3]
    assert live.sync_live


def test_copy_and_deepcopy_produce_inert_copies_and_reject_dead(sw: Syncwave) -> None:
    class Box(SyncModel):
        items: SyncList[int] = SyncList()

    @sync_dataclass
    class Point:
        x: int = 1
        tags: SyncList[str] = field(default_factory=SyncList)

    d = sw.create_store(SyncDict[str, int], name="d", default={"a": 1})
    lst = sw.create_store(SyncList[int], name="l", default=[1, 2])
    st = sw.create_store(SyncSet[int], name="s", default={1, 2})
    box = sw.create_store(Box, name="box", default={"items": [10]})
    pt = sw.create_store(Point, name="pt", default={"x": 5, "tags": ["a"]})

    objs: list[tuple[str, Any]] = [
        ("d", d),
        ("l", lst),
        ("s", st),
        ("box", box),
        ("pt", pt),
    ]
    for _, obj in objs:
        shallow = copy.copy(obj)
        deep = copy.deepcopy(obj)
        assert shallow.sync_state is SyncState.INERT
        assert deep.sync_state is SyncState.INERT
        assert shallow == obj
        assert deep == obj

    # Mutating copied box/point does not affect live store.
    box_copy = copy.deepcopy(box)
    box_copy.items.append(99)
    assert list(box.items) == [10]

    pt_copy = copy.deepcopy(pt)
    pt_copy.tags.append("b")
    assert list(pt.tags) == ["a"]

    # Deleting stores kills objects; copy/deepcopy on dead objects must raise.
    for name, obj in objs:
        del sw[name]
        assert obj.sync_state is SyncState.DEAD
        with pytest.raises(DeadReferenceError):
            copy.copy(obj)
        with pytest.raises(DeadReferenceError):
            copy.deepcopy(obj)


def test_dead_reference_rejected_directly_and_nested_including_unions(
    sw: Syncwave,
) -> None:
    # Regression test (see .references/notes.md): DeadReferenceError must propagate
    # unwrapped through Pydantic validators, even inside nested structures and unions.
    class Wrapper(SyncModel):
        data: SyncList[int] | list[int] = SyncList()

    a = sw.create_store(SyncList[int], name="a", default=[1, 2])
    del sw["a"]
    assert a.sync_state is SyncState.DEAD

    b = sw.create_store(SyncList[int], name="b")
    with pytest.raises(DeadReferenceError):
        sw["b"] = a
    assert list(b) == []

    nested = sw.create_store(SyncDict[str, SyncList[int]], name="nested")
    with pytest.raises(DeadReferenceError):
        nested["dead"] = a
    assert "dead" not in nested

    union_store = sw.create_store(SyncList[int] | list[int], name="u")
    with pytest.raises(DeadReferenceError):
        sw["u"] = a
    assert union_store == []

    wrapper = sw.create_store(Wrapper, name="wrapper")
    with pytest.raises(DeadReferenceError):
        wrapper.data = a
    with pytest.raises(DeadReferenceError):
        sw["wrapper"] = {"data": a}

    # Dead SyncModel rejected when inserted into another store.
    class Item(SyncModel):
        name: str

    items = sw.create_store(SyncList[Item], name="items")
    items.append(Item(name="first"))
    dead_item = items[0]
    del items[0]
    assert dead_item.sync_state is SyncState.DEAD

    with pytest.raises(DeadReferenceError):
        items.append(dead_item)


def test_base_classes_cannot_be_instantiated_subclassed_or_used_as_stores(
    sw: Syncwave,
) -> None:
    with pytest.raises(TypeError, match="cannot be instantiated"):
        Reactive()

    with pytest.raises(TypeError, match="cannot be subclassed"):

        class BadReactive(Reactive):
            pass

    with pytest.raises(TypeError, match="cannot be instantiated"):
        SyncCollection()

    with pytest.raises(TypeError, match="cannot be subclassed"):

        class BadCollection(SyncCollection):  # ty: ignore[subclass-of-final-class, invalid-argument-type]
            pass

    with pytest.raises(TypeError, match="class registration"):
        SyncCollection.register(list)

    for forbidden in (SyncModel, SyncRoot):
        with pytest.raises(TypeError, match="cannot be used here"):
            sw.create_store(forbidden, name="bad")

    for non_schema in (Reactive, SyncCollection, Syncwave):
        with pytest.raises(TypeError, match="not supported by Pydantic"):
            sw.create_store(non_schema, name="bad")

    # Reactive type inside non-reactive container breaks the reactive chain.
    with pytest.raises(TypeError, match="not a reactive container"):
        sw.create_store(list[SyncList[int]], name="broken_chain")

    class PlainModel(BaseModel):
        tags: SyncList[str] = SyncList()

    with pytest.raises(TypeError, match="breaks the reactive chain"):
        sw.create_store(PlainModel, name="broken_model")
