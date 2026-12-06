from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal
from enum import Enum, Flag, IntEnum, StrEnum
from ipaddress import IPv4Address
from pathlib import Path
from typing import Annotated, Any, Generic, Literal, TypeVar
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError
from syncwave import (
    DeadReferenceError,
    Reactive,
    SyncCollection,
    SyncDict,
    SyncList,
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
