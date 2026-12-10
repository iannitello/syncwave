from __future__ import annotations

import json
from collections.abc import (
    Mapping,
    MutableMapping,
    MutableSequence,
    MutableSet,
    Sequence,
    Set as AbstractSet,
)
from datetime import date, datetime
from decimal import Decimal
from enum import Enum, Flag, IntEnum, StrEnum
from ipaddress import IPv4Address
from pathlib import Path
from typing import Annotated, Any, Generic, Literal, TypeVar
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError, field_validator
from syncwave import (
    DeadReferenceError,
    Reactive,
    SyncCollection,
    SyncDict,
    SyncList,
    SyncModel,
    SyncSet,
    SyncState,
    Syncwave,
)
from syncwave.io import io


class _Color(StrEnum):
    RED = "red"
    BLUE = "blue"


class _Priority(IntEnum):
    LOW = 1
    HIGH = 2


class _StrValEnum(Enum):
    A = "a"
    B = "b"


class _IntValEnum(Enum):
    ONE = 1
    TWO = 2


class _MyFlag(Flag):
    READ = 1
    WRITE = 2


class _UnhashableValEnum(Enum):
    LIST = [1, 2]  # ruff: ignore[mutable-class-default]


class _IndexLike:
    def __init__(self, idx: int) -> None:
        self._idx = idx

    def __index__(self) -> int:
        return self._idx


def test_sync_collection_hierarchy(sw: Syncwave) -> None:
    d = sw.create_store(SyncDict[str, int], name="d")
    lst = sw.create_store(SyncList[int], name="l")
    st = sw.create_store(SyncSet[int], name="s")

    for obj, cls in ((d, SyncDict), (lst, SyncList), (st, SyncSet)):
        assert isinstance(obj, SyncCollection)
        assert isinstance(obj, Reactive)
        assert issubclass(cls, SyncCollection)
        assert issubclass(cls, Reactive)
    assert issubclass(SyncCollection, Reactive)


def test_sync_dict_basic_and_nested(sw: Syncwave) -> None:
    playlists: Any = sw.create_store(SyncDict[str, SyncList[str]], name="playlists")
    playlists["synthwave"] = []
    synth = playlists["synthwave"]
    assert isinstance(synth, SyncList)
    assert synth.sync_live

    synth.append("Nightcall")
    assert playlists["synthwave"] == ["Nightcall"]
    assert json.loads(io.read_json(sw.root_path / "playlists.json")) == {
        "synthwave": ["Nightcall"]
    }

    # Replacing existing key updates nested SyncList in place.
    playlists["synthwave"] = ["Resonance"]
    assert synth == ["Resonance"]
    assert synth.sync_live

    # Store-level replacement updates existing keys, adds new ones, and kills removed.
    sw["playlists"] = {"synthwave": ["Sunset"], "ambient": ["Stars"]}
    assert synth == ["Sunset"]
    assert synth.sync_live
    ambient = playlists["ambient"]
    assert ambient == ["Stars"]
    sw["playlists"] = {"ambient": ["Moon"]}
    assert synth.sync_state is SyncState.DEAD
    assert ambient == ["Moon"]

    # Deleting key kills nested reference.
    del playlists["ambient"]
    assert ambient.sync_state is SyncState.DEAD
    with pytest.raises(DeadReferenceError):
        ambient.append("dead")

    # Non-empty default initializes nested reactive collections on create_store.
    seeded = sw.create_store(
        SyncDict[str, SyncList[int]],
        name="seeded_dict",
        default={"a": [1, 2]},
    )
    assert seeded["a"].sync_live
    assert seeded["a"] == [1, 2]


def test_sync_dict_inert_equality_and_repr(sw: Syncwave) -> None:
    inert = SyncDict({"a": 1}, b=2)
    assert inert["a"] == 1
    assert len(inert) == 2
    assert list(inert) == ["a", "b"]
    assert inert == {"a": 1, "b": 2}
    assert inert == SyncDict(a=1, b=2)
    assert (inert == [1, 2]) is False
    assert str(inert) == "{'a': 1, 'b': 2}"
    assert "(inert)" in repr(inert)
    with pytest.raises(TypeError):
        hash(inert)

    live = sw.create_store(SyncDict[str, int], name="live", default={"a": 1})
    assert live == {"a": 1}
    assert live == SyncDict(a=1)
    assert "(live)" in repr(live)
    del live["a"]
    assert live == {}
    live["a"] = 1

    other = sw.create_store(SyncDict[str, int], name="other", default={"a": 1})
    assert live == other
    del sw["other"]
    with pytest.raises(DeadReferenceError):
        _ = live == other


def test_sync_dict_key_types_accepted(sw: Syncwave) -> None:
    d_int = sw.create_store(SyncDict[int, str], name="d_int")
    d_int[1] = "one"
    assert d_int[1] == "one"
    assert json.loads(io.read_json(sw.root_path / "d_int.json")) == {"1": "one"}

    uid = uuid4()
    d_uuid = sw.create_store(SyncDict[UUID, int], name="d_uuid")
    d_uuid[uid] = 5
    assert d_uuid[uid] == 5

    d_lit = sw.create_store(SyncDict[Literal["light", "dark"], int], name="d_lit")
    d_lit["light"] = 1
    assert d_lit["light"] == 1

    d_strenum = sw.create_store(SyncDict[_Color, int], name="d_strenum")
    d_strenum[_Color.RED] = 10
    assert d_strenum[_Color.RED] == 10

    d_intenum = sw.create_store(SyncDict[_Priority, str], name="d_intenum")
    d_intenum[_Priority.HIGH] = "urgent"
    assert d_intenum[_Priority.HIGH] == "urgent"

    d_strval = sw.create_store(SyncDict[_StrValEnum, int], name="d_strval")
    d_strval[_StrValEnum.A] = 1
    assert d_strval[_StrValEnum.A] == 1

    # Additional whitelisted key types + Annotated key.
    sw.create_store(SyncDict[Annotated[int, "meta"], str], name="d_ann")
    sw.create_store(SyncDict[Decimal, int], name="d_dec")
    sw.create_store(SyncDict[date, int], name="d_date")
    sw.create_store(SyncDict[datetime, int], name="d_dt")
    sw.create_store(SyncDict[Path, int], name="d_path")
    sw.create_store(SyncDict[IPv4Address, int], name="d_ip")

    # Bare SyncDict defaults to SyncDict[str, Any].
    bare: Any = sw.create_store(SyncDict, name="bare")
    bare["ok"] = [1, "mixed"]
    with pytest.raises(ValidationError):
        bare[1] = "bad_key"


def test_sync_dict_key_types_rejected(sw: Syncwave) -> None:
    # Bare dict is rejected.
    with pytest.raises(TypeError, match="bare `dict`"):
        sw.create_store(dict, name="bare_dict")

    # Union key is rejected.
    with pytest.raises(TypeError, match="unions are always rejected"):
        sw.create_store(SyncDict[int | str, int], name="union_key")

    # Non-string Literal key is rejected.
    with pytest.raises(TypeError, match="only have string members"):
        sw.create_store(SyncDict[Literal[1, 2], int], name="int_lit")

    # Flag enum key is rejected.
    with pytest.raises(TypeError, match="flag enums"):
        sw.create_store(SyncDict[_MyFlag, int], name="flag_key")

    # Plain non-string Enum key is rejected.
    with pytest.raises(TypeError, match="enums must subclass"):
        sw.create_store(SyncDict[_IntValEnum, int], name="intval_enum")

    # Unhashable key is rejected.
    with pytest.raises(TypeError, match="not hashable"):
        sw.create_store(SyncDict[list[int], int], name="unhashable_key")

    # Unsupported hashable key (tuple) is rejected.
    with pytest.raises(TypeError, match="Invalid dict key type"):
        sw.create_store(SyncDict[tuple[int, int], int], name="tuple_key")

    # JSON key collision in Literal (str and StrEnum member with same value).
    with pytest.raises(TypeError, match="collide"):
        sw.create_store(SyncDict[Literal["red", _Color.RED], int], name="collision")

    # Plain Enum with string values is not a str subclass, so rejected in Literal.
    with pytest.raises(TypeError, match="only have string members"):
        sw.create_store(
            SyncDict[Literal["a", _StrValEnum.A], int], name="plain_enum_lit"
        )

    # Wrong number of type arguments on SyncDict/SyncList/SyncSet.
    with pytest.raises(TypeError):
        sw.create_store(SyncDict[int], name="bad_dict_arity")
    with pytest.raises(TypeError):
        sw.create_store(SyncList[int, str], name="bad_list_arity")  # ty: ignore[invalid-type-arguments]
    with pytest.raises(TypeError):
        sw.create_store(SyncSet[int, str], name="bad_set_arity")  # ty: ignore[invalid-type-arguments]


def test_sync_list_operations_and_position_identity(sw: Syncwave) -> None:
    tags: Any = sw.create_store(SyncList[str], name="tags")
    tags.append("a")
    tags.extend(["b", "c"])
    assert tags[_IndexLike(1)] == "b"
    tags[0] = "A"
    del tags[1]
    assert tags == ["A", "c"]
    assert tags == SyncList(["A", "c"])
    assert (tags == ("A", "c")) is False
    assert str(tags) == "['A', 'c']"
    assert "(live)" in repr(tags)

    with pytest.raises(TypeError, match="Slice indices"):
        _ = tags[0:1]
    with pytest.raises(TypeError, match="must be integers"):
        _ = tags["0"]

    # Position-based identity on reactive items (seeded via default).
    songs: Any = sw.create_store(
        SyncList[SyncDict[str, str]],
        name="songs",
        default=[{"title": "Sweet"}, {"title": "Dreams"}],
    )
    pos0 = songs[0]
    pos1 = songs[1]
    assert pos0.sync_live

    # Direct slot replacement updates the reactive item in place.
    songs[0] = {"title": "First"}
    assert pos0["title"] == "First"
    assert pos0.sync_live
    songs[1] = {"title": "Second"}

    songs.insert(0, {"title": "NewFirst"})
    assert pos0["title"] == "NewFirst"
    assert pos1["title"] == "First"
    assert songs[2]["title"] == "Second"

    # Deleting index 0 shifts positions and kills the last slot.
    pos2 = songs[2]
    del songs[0]
    assert pos0["title"] == "First"
    assert pos1["title"] == "Second"
    assert pos2.sync_state is SyncState.DEAD

    # Store-level replacement growing, equal-length, and shrinking a reactive list.
    sw["songs"] = [{"title": "A"}, {"title": "B"}, {"title": "C"}]
    assert pos0["title"] == "A"
    assert len(songs) == 3
    sw["songs"] = [{"title": "X"}, {"title": "Y"}, {"title": "Z"}]
    assert pos0["title"] == "X"
    sw["songs"] = [{"title": "Only"}]
    assert pos1.sync_state is SyncState.DEAD

    # Inert SyncList and bare SyncList.
    inert = SyncList([1, 2])
    inert.insert(1, 9)
    del inert[0]
    assert inert == [9, 2]
    assert "(inert)" in repr(inert)

    bare_list = sw.create_store(SyncList, name="bare_list")
    bare_list.append({"mixed": 1})
    bare_list.append("ok")
    assert len(bare_list) == 2

    # Dead SyncList equality raises DeadReferenceError.
    other = sw.create_store(SyncList[str], name="other_tags", default=["A", "c"])
    del sw["other_tags"]
    with pytest.raises(DeadReferenceError):
        _ = tags == other


def test_sync_set_operations_and_hashable_checks(sw: Syncwave) -> None:
    ids = sw.create_store(SyncSet[int], name="ids")
    ids.add(1)
    ids.add(2)
    ids.add(1)
    assert 1 in ids
    assert len(ids) == 2
    assert set(ids) == {1, 2}
    assert ids == {1, 2}
    assert ids == frozenset({1, 2})
    assert ids == SyncSet({1, 2})
    assert (ids == [1, 2]) is False
    assert "(live)" in repr(ids)
    assert sorted(json.loads(io.read_json(sw.root_path / "ids.json"))) == [1, 2]

    ids.discard(999)  # missing item is a no-op
    ids.discard(2)
    assert ids == {1}

    # Store-level replacement updates live SyncSet in place.
    sw["ids"] = {10, 20}
    assert ids == {10, 20}
    assert ids.sync_live

    # Inert SyncSet & bare SyncSet.
    inert = SyncSet([1, 2])
    inert.add(3)
    inert.discard(1)
    assert inert == {2, 3}
    assert str(inert) == str({2, 3})

    bare_set = sw.create_store(SyncSet, name="bare_set")
    bare_set.add("x")
    bare_set.add(1)
    assert len(bare_set) == 2

    # Dead SyncSet equality raises DeadReferenceError.
    other = sw.create_store(SyncSet[int], name="other_ids", default={1})
    del sw["other_ids"]
    with pytest.raises(DeadReferenceError):
        _ = ids == other

    # Hashable compound types accepted.
    sw.create_store(SyncSet[tuple[int, str]], name="set_tuple")
    sw.create_store(SyncSet[frozenset[int]], name="set_fset")
    sw.create_store(SyncSet[int | str], name="set_union")
    sw.create_store(SyncSet[Literal["a", "b"]], name="set_lit")
    sw.create_store(SyncSet[Annotated[int, "m"]], name="set_ann")

    # Unhashable and reactive items rejected.
    with pytest.raises(TypeError, match="hashable"):
        sw.create_store(SyncSet[list[int]], name="bad_list")
    with pytest.raises(TypeError, match="hashable"):
        sw.create_store(SyncSet[SyncList[int]], name="bad_synclist")
    with pytest.raises(TypeError, match="hashable"):
        sw.create_store(SyncSet[tuple[int, list[int]]], name="bad_tuple")
    with pytest.raises(TypeError, match="hashable"):
        sw.create_store(SyncSet[_UnhashableValEnum], name="bad_enum")
    with pytest.raises(TypeError, match="hashable"):
        sw.create_store(set[list[int]], name="bad_plain_set")


def test_generic_collection_subclasses(sw: Syncwave) -> None:
    T = TypeVar("T")

    class Tags(SyncList[str]):
        pass

    class BoxMap(SyncDict[str, T], Generic[T]):
        pass

    tags = sw.create_store(Tags, name="sub_tags")
    tags.append("hi")
    assert isinstance(tags, Tags)
    assert list(tags) == ["hi"]

    box_map = sw.create_store(BoxMap[int], name="sub_map")
    box_map["n"] = 7
    assert box_map["n"] == 7

    with pytest.raises(TypeError, match="not generic"):
        sw.create_store(Tags[int], name="bad_sub")  # ty: ignore[not-subscriptable]

    with pytest.raises(TypeError, match="expects 1 type argument"):
        sw.create_store(BoxMap[int, str], name="bad_arity")  # ty: ignore[invalid-type-arguments]

    bare_box = sw.create_store(BoxMap, name="bare_box")
    bare_box["k"] = "anything"
    assert bare_box["k"] == "anything"

    class Mixin:
        pass

    class MixedTags(Mixin, SyncList[str]):
        pass

    class BareSub(SyncList):
        pass

    mixed = sw.create_store(MixedTags, name="mixed_tags")
    mixed.append("ok")
    assert list(mixed) == ["ok"]

    sub_ints = sw.create_store(BareSub[int], name="bare_sub_ints")  # ty: ignore[not-subscriptable]
    sub_ints.append(42)
    assert list(sub_ints) == [42]


def test_collections_abc_compatibility_and_no_leaked_mixins(sw: Syncwave) -> None:
    d = sw.create_store(SyncDict[str, int], name="d")
    lst = sw.create_store(SyncList[int], name="l")
    st = sw.create_store(SyncSet[int], name="s")

    assert isinstance(d, MutableMapping)
    assert isinstance(lst, MutableSequence)
    assert isinstance(st, MutableSet)

    abc_dunders = {
        "__contains__",
        "__iter__",
        "__reversed__",
        "__eq__",
        "__le__",
        "__lt__",
        "__ge__",
        "__gt__",
        "__and__",
        "__or__",
        "__sub__",
        "__xor__",
        "__iand__",
        "__ior__",
        "__isub__",
        "__ixor__",
        "__iadd__",
    }
    for sync_cls, bases in (
        (SyncDict, (Mapping, MutableMapping)),
        (SyncList, (Sequence, MutableSequence)),
        (SyncSet, (AbstractSet, MutableSet)),
    ):
        for base in bases:
            for name, attr in base.__dict__.items():
                if name.startswith("_") and name not in abc_dunders:
                    continue
                if callable(attr):
                    assert name in sync_cls.__dict__, (
                        f"{sync_cls.__name__} leaked mixin {base.__name__}.{name}"
                    )


def test_sync_dict_full_interface(sw: Syncwave) -> None:
    class CustomMapping:
        def keys(self) -> list[str]:
            return ["c", "d"]

        def __getitem__(self, k: str) -> int:
            return {"c": 3, "d": 4}[k]

    d = sw.create_store(SyncDict[str, int], name="d", default={"a": 1, "b": 2})

    # Views, iteration, containment, reversed, get, copy.
    assert "a" in d
    assert "z" not in d
    assert list(d) == ["a", "b"]
    assert list(reversed(d)) == ["b", "a"]
    assert list(d.keys()) == ["a", "b"]
    assert list(d.values()) == [1, 2]
    assert list(d.items()) == [("a", 1), ("b", 2)]
    assert d.get("a") == 1
    assert d.get("missing") is None
    assert d.get("missing", 99) == 99

    snap = d.copy()
    assert snap.sync_state is SyncState.INERT
    assert snap == {"a": 1, "b": 2}

    # update: mapping, custom .keys(), iterable of pairs, kwargs + all-or-nothing.
    d.update(CustomMapping())
    d.update([("e", 5)], f=6)
    assert d == {"a": 1, "b": 2, "c": 3, "d": 4, "e": 5, "f": 6}
    with pytest.raises(ValidationError):
        d.update({"a": 999, "bad": "not_int"})  # ty: ignore[no-matching-overload]
    assert d["a"] == 1
    assert "bad" not in d

    # setdefault (existing & missing, plus detaching non-reactive leaves).
    assert d.setdefault("a", 100) == 1
    assert d.setdefault("g", 7) == 7
    assert d["g"] == 7

    nested_plain = sw.create_store(
        SyncDict[str, list[int]], name="nested_plain", default={"x": [1]}
    )
    nested_plain.get("x", []).append(99)
    nested_plain.setdefault("x", []).append(99)
    nested_plain.setdefault("y", [2]).append(99)
    next(iter(nested_plain.values())).append(99)
    next(iter(nested_plain.items()))[1].append(99)
    assert nested_plain == {"x": [1], "y": [2]}

    # pop, popitem, and clear on non-reactive live SyncDict.
    plain_d = sw.create_store(
        SyncDict[str, int], name="plain_d", default={"a": 1, "b": 2, "c": 3}
    )
    assert plain_d.pop("a") == 1
    assert plain_d.popitem() == ("c", 3)
    plain_d.clear()
    assert plain_d == {}

    # pop and popitem: reactive values returned DEAD, missing default untouched.
    reactive_d = sw.create_store(
        SyncDict[str, SyncList[int]],
        name="reactive_d",
        default={"first": [1], "second": [2]},
    )
    first_ref = reactive_d["first"]
    second_ref = reactive_d["second"]

    # Missing key with live reactive default must NOT kill the default.
    assert reactive_d.pop("missing", first_ref) is first_ref
    assert first_ref.sync_live
    with pytest.raises(KeyError):
        reactive_d.pop("missing")

    popped = reactive_d.pop("first")
    assert popped is first_ref
    assert popped.sync_state is SyncState.DEAD
    with pytest.raises(DeadReferenceError):
        popped.append(9)

    k, popped_item = reactive_d.popitem()
    assert k == "second"
    assert popped_item is second_ref
    assert popped_item.sync_state is SyncState.DEAD
    with pytest.raises(KeyError):
        reactive_d.popitem()

    # clear kills all reactive children.
    reactive_d["k1"] = SyncList([10])
    k1_ref = reactive_d["k1"]
    reactive_d.clear()
    assert len(reactive_d) == 0
    assert k1_ref.sync_state is SyncState.DEAD

    # Inert SyncDict interface.
    inert = SyncDict({"a": 1})
    inert.update({"b": 2})
    assert list(reversed(inert)) == ["b", "a"]
    assert inert.pop("a") == 1
    assert inert.popitem() == ("b", 2)
    assert inert.setdefault("c", 3) == 3
    inert.clear()
    assert inert == {}

    # Dead SyncDict raises DeadReferenceError everywhere.
    del sw["d"]
    for op in (
        lambda: "a" in d,
        lambda: list(reversed(d)),
        lambda: d.keys(),
        lambda: d.items(),
        lambda: d.values(),
        lambda: d.get("a"),
        lambda: d.pop("a"),
        lambda: d.popitem(),
        lambda: d.clear(),
        lambda: d.update({"a": 1}),
        lambda: d.setdefault("a", 1),
        lambda: d.copy(),
    ):
        with pytest.raises(DeadReferenceError):
            op()


def test_sync_list_full_interface_and_fast_paths(sw: Syncwave) -> None:
    nums = sw.create_store(SyncList[int], name="nums", default=[3, 1, 2, 1])

    # Read operations.
    assert 2 in nums
    assert 99 not in nums
    assert list(nums) == [3, 1, 2, 1]
    assert list(reversed(nums)) == [1, 2, 1, 3]
    assert nums.index(1) == 1
    assert nums.index(1, 2) == 3
    assert nums.count(1) == 2
    with pytest.raises(ValueError):
        nums.index(999)

    # Non-reactive iteration detaches mutable items.
    nested_plain = sw.create_store(SyncList[list[int]], name="ll", default=[[1], [2]])
    next(iter(nested_plain)).append(99)
    next(reversed(nested_plain)).append(99)
    assert nested_plain == [[1], [2]]

    # insert (middle & tail), sort, reverse, remove, clear, pop, extend, +=.
    nums.insert(1, 99)
    assert nums == [3, 99, 1, 2, 1]
    nums.insert(100, 100)
    assert nums == [3, 99, 1, 2, 1, 100]
    nums.remove(99)
    nums.remove(100)

    nums.sort()
    assert nums == [1, 1, 2, 3]
    nums.sort(reverse=True)
    assert nums == [3, 2, 1, 1]
    nums.reverse()
    assert nums == [1, 1, 2, 3]
    nums.remove(1)
    assert nums == [1, 2, 3]
    with pytest.raises(ValueError):
        nums.remove(999)
    assert nums.pop() == 3
    assert nums.pop(0) == 1
    assert nums == [2]
    nums.reverse()  # length <= 1 no-op
    assert nums == [2]
    with pytest.raises(IndexError):
        nums.pop(5)

    with pytest.raises(ValidationError):
        nums.extend([10, "bad"])  # ty: ignore[invalid-argument-type]
    assert nums == [2]
    nums.extend([4, 6])
    assert nums == [2, 4, 6]

    nums_ref = nums
    nums += [8]
    assert nums is nums_ref
    assert nums == [2, 4, 6, 8]
    with pytest.raises(ValidationError):
        nums += [10, "bad"]  # ty: ignore[unsupported-operator]
    assert nums == [2, 4, 6, 8]

    nums.clear()
    assert nums == []
    with pytest.raises(IndexError):
        nums.pop()

    # Reactive SyncList: contains/index/count/remove, insert tail, pop, sort, reverse.
    class Item(SyncModel):
        val: int

    items = sw.create_store(
        SyncList[Item], name="items", default=[{"val": 3}, {"val": 1}, {"val": 2}]
    )
    pos0, pos1, pos2 = items[0], items[1], items[2]

    assert pos1 in items
    assert items.index(pos1) == 1
    assert items.count(pos1) == 1

    items.insert(len(items), Item(val=4))
    assert len(items) == 4 and items[3].val == 4
    items.remove(items[3])
    assert len(items) == 3

    items.sort(key=lambda x: x.val)
    assert [pos0.val, pos1.val, pos2.val] == [1, 2, 3]
    assert pos0.sync_live and pos1.sync_live and pos2.sync_live

    items.reverse()
    assert [pos0.val, pos1.val, pos2.val] == [3, 2, 1]

    # Tail pop returns the exact ref, now dead.
    popped_tail = items.pop()
    assert popped_tail is pos2
    assert popped_tail.sync_state is SyncState.DEAD
    assert [pos0.val, pos1.val] == [3, 2]

    # Dead item passed to contains/index/count/remove raises DeadReferenceError.
    for dead_op in (
        lambda: popped_tail in items,
        lambda: items.index(popped_tail),
        lambda: items.count(popped_tail),
        lambda: items.remove(popped_tail),
    ):
        with pytest.raises(DeadReferenceError):
            dead_op()

    # Middle pop(0) shifts position refs, kills old tail, returns dead slot 0 data.
    popped_head = items.pop(0)
    assert popped_head.sync_state is SyncState.DEAD
    assert "val=3" in repr(popped_head)
    assert pos0.sync_live and pos0.val == 2
    assert pos1.sync_state is SyncState.DEAD

    items.clear()
    assert pos0.sync_state is SyncState.DEAD
    assert len(items) == 0

    # Union SyncList with mixed reactive and non-reactive items.
    mixed_u: Any = sw.create_store(SyncList[SyncDict[str, int] | int], name="mixed_u")
    mixed_u.append({"a": 1})
    mixed_u.append(10)
    mixed_u.append(20)
    assert isinstance(mixed_u[0], SyncDict) and mixed_u[0].sync_live
    del mixed_u[-1]  # tail delete of non-reactive item
    assert mixed_u.pop() == 10  # tail pop of non-reactive item
    mixed_u.insert(0, 5)
    assert mixed_u.pop(0) == 5  # middle pop of non-reactive item
    assert mixed_u == [{"a": 1}]

    # Fast-path O(1) verification: append and tail pop do not re-validate earlier items.
    validations = 0

    class Counted(SyncModel):
        n: int

        @field_validator("n")
        @classmethod
        def count_val(cls, v: int) -> int:
            nonlocal validations
            validations += 1
            return v

    counted = sw.create_store(SyncList[Counted], name="counted")
    for i in range(10):
        before = validations
        counted.append(Counted(n=i))
        # Constant number of validations per append (does not grow with list length).
        assert validations - before <= 4

    before_pop = validations
    popped_c = counted.pop()
    assert popped_c.sync_state is SyncState.DEAD
    assert validations == before_pop

    # Inert SyncList += returns self.
    inert = SyncList([1, 2])
    inert_ref = inert
    inert += [3]
    assert inert is inert_ref
    assert isinstance(inert, SyncList)
    assert inert == [1, 2, 3]
    inert.sort()
    inert.reverse()
    assert inert == [3, 2, 1]

    # Dead SyncList raises DeadReferenceError everywhere.
    del sw["nums"]
    for op in (
        lambda: 1 in nums,
        lambda: list(nums),
        lambda: list(reversed(nums)),
        lambda: nums.index(1),
        lambda: nums.count(1),
        lambda: nums.append(1),
        lambda: nums.extend([1]),
        lambda: nums.insert(0, 1),
        lambda: nums.pop(),
        lambda: nums.remove(1),
        lambda: nums.clear(),
        lambda: nums.reverse(),
        lambda: nums.sort(),
        lambda: nums.copy(),
        lambda: nums.__iadd__([1]),
    ):
        with pytest.raises(DeadReferenceError):
            op()


def test_sync_set_full_interface(sw: Syncwave) -> None:
    s = sw.create_store(SyncSet[int], name="s", default={1, 2, 3})
    other = sw.create_store(SyncSet[int], name="other", default={3, 4})

    # Comparisons and predicates (both directions).
    assert s.isdisjoint({4, 5})
    assert not s.isdisjoint(other)
    assert s <= {1, 2, 3}
    assert {1, 2} < s
    assert s >= {1, 2}
    assert {1, 2, 3, 4} > s
    assert not (s < s)
    assert s <= s
    assert not (s <= other)
    # Non-set AbstractSet (dict_keys) works as set operand.
    assert (s & {2: "x", 3: "y", 9: "z"}.keys()) == {2, 3}

    # Non-set operands raise TypeError on all comparison, binary, and in-place ops.
    bad_list: Any = [1, 2, 3]
    for bad_op in (
        lambda: s <= bad_list,
        lambda: s < bad_list,
        lambda: s >= bad_list,
        lambda: s > bad_list,
        lambda: s | bad_list,
        lambda: s & bad_list,
        lambda: s - bad_list,
        lambda: s ^ bad_list,
        lambda: s.__ior__(bad_list),
        lambda: s.__iand__(bad_list),
        lambda: s.__isub__(bad_list),
        lambda: s.__ixor__(bad_list),
    ):
        with pytest.raises(TypeError):
            res = bad_op()
            if res is NotImplemented:
                raise TypeError

    # Non-mutating operators.
    u = s | {4}
    assert u.sync_state is SyncState.INERT
    assert u == {1, 2, 3, 4}
    assert (s & other) == {3}
    assert (s - other) == {1, 2}
    assert (s ^ other) == {1, 2, 4}
    assert s.copy() == {1, 2, 3}
    assert s.copy().sync_state is SyncState.INERT

    # Mutating operations + all-or-nothing atomicity.
    with pytest.raises(ValidationError):
        s.update([10, "bad"])  # ty: ignore[invalid-argument-type]
    assert s == {1, 2, 3}

    s.update([4], [5])
    assert s == {1, 2, 3, 4, 5}
    s.remove(5)
    assert s == {1, 2, 3, 4}
    with pytest.raises(KeyError):
        s.remove(999)

    popped = s.pop()
    assert popped in {1, 2, 3, 4}
    s.clear()
    assert s == set()
    with pytest.raises(KeyError):
        s.pop()

    # In-place operators return self and validate all-or-nothing.
    s.update([1, 2])
    s_ref = s
    with pytest.raises(ValidationError):
        s |= {9, "bad"}  # ty: ignore[unsupported-operator]
    assert s == {1, 2}
    s |= {3}
    assert s is s_ref and s == {1, 2, 3}
    s &= {2, 3, 4}
    assert s is s_ref and s == {2, 3}
    s -= {2}
    assert s is s_ref and s == {3}
    with pytest.raises(ValidationError):
        s ^= {3, "bad"}  # ty: ignore[unsupported-operator]
    assert s == {3}
    s ^= {3, 5}
    assert s is s_ref and s == {5}
    with pytest.raises(TypeError):
        s |= [6]  # ty: ignore[unsupported-operator]

    # Inert SyncSet in-place operators return self and reject non-set operands.
    inert = SyncSet({1, 2})
    inert_ref = inert
    inert |= {3}
    assert inert is inert_ref
    inert &= {2, 3}
    assert inert is inert_ref
    inert -= {2}
    assert inert is inert_ref
    inert ^= {3, 4}
    assert inert is inert_ref
    assert isinstance(inert, SyncSet)
    assert inert == {4}
    with pytest.raises(TypeError):
        inert |= [5]  # ty: ignore[unsupported-operator]

    # Live SyncList coerced into a SyncSet store via cross-collection validation.
    src_list = sw.create_store(SyncList[int], name="src_list", default=[7, 8, 7])
    sw["s"] = src_list
    assert s == {7, 8}

    # Dead SyncSet raises DeadReferenceError everywhere.
    del sw["s"]
    for op in (
        lambda: 1 in s,
        lambda: list(s),
        lambda: len(s),
        lambda: s.isdisjoint({1}),
        lambda: other.isdisjoint(s),
        lambda: s <= {1},
        lambda: {1} <= s,
        lambda: s < {1},
        lambda: {1} < s,
        lambda: s >= {1},
        lambda: s > {1},
        lambda: s | {1},
        lambda: s & {1},
        lambda: s - {1},
        lambda: s ^ {1},
        lambda: s.add(1),
        lambda: s.discard(1),
        lambda: s.remove(1),
        lambda: s.pop(),
        lambda: s.clear(),
        lambda: s.update({1}),
        lambda: s.__ior__({1}),
        lambda: s.__iand__({1}),
        lambda: s.__isub__({1}),
        lambda: s.__ixor__({1}),
        lambda: s.copy(),
    ):
        with pytest.raises(DeadReferenceError):
            op()
