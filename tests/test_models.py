from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal, Self

import pytest
from pydantic import (
    BaseModel,
    ConfigDict,
    Discriminator,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic.dataclasses import dataclass as py_dataclass
from syncwave import (
    DeadReferenceError,
    SyncDict,
    SyncList,
    SyncModel,
    SyncRoot,
    SyncSet,
    SyncState,
    Syncwave,
    is_sync_dataclass,
    sync_dataclass,
)
from syncwave.io import io


def test_sync_model_fields_reactivity_and_validation(sw: Syncwave) -> None:
    class Window(SyncModel):
        width: int = 800
        height: int = 600

    class Settings(SyncModel):
        volume: int = 8
        theme: Literal["light", "dark"] = "light"
        recent_files: SyncList[str] = []  # ty: ignore[invalid-assignment]  # ruff: ignore[mutable-class-default]
        window: Window = Window()

    # Inert model mutations and deletions bypass store validation.
    inert = Settings()
    inert.volume = 3
    assert inert.volume == 3
    del inert.volume
    assert not hasattr(inert, "volume")

    settings = sw.create_store(Settings, name="settings")
    assert settings.sync_live
    assert isinstance(settings.recent_files, SyncList)
    assert settings.recent_files.sync_live
    assert settings.window.sync_live

    settings.volume = 5
    settings.recent_files.append("notes.txt")
    settings.window.width = 1024

    data = json.loads(io.read_json(sw.root_path / "settings.json"))
    assert data == {
        "volume": 5,
        "theme": "light",
        "recent_files": ["notes.txt"],
        "window": {"width": 1024, "height": 600},
    }

    with pytest.raises(ValidationError):
        settings.volume = "loud"  # ty: ignore[invalid-assignment]

    # Updating reactive field via plain data updates live child in place.
    recent_ref = settings.recent_files
    window_ref = settings.window
    settings.recent_files = ["a.txt", "b.txt"]  # ty: ignore[invalid-assignment]
    settings.window = {"width": 640, "height": 480}  # ty: ignore[invalid-assignment]
    assert list(recent_ref) == ["a.txt", "b.txt"]
    assert window_ref.width == 640

    # Updating entire store updates model and nested refs in place.
    sw["settings"] = {"volume": 1, "theme": "dark"}
    assert settings.volume == 1
    assert settings.theme == "dark"
    assert list(recent_ref) == []
    assert window_ref.width == 800

    # Tracked fields cannot be deleted on a live instance.
    with pytest.raises(AttributeError, match="Cannot delete field"):
        del settings.volume

    # Dead model raises DeadReferenceError on field reads and writes.
    del sw["settings"]
    assert settings.sync_state is SyncState.DEAD
    assert recent_ref.sync_state is SyncState.DEAD
    with pytest.raises(DeadReferenceError):
        _ = settings.volume
    with pytest.raises(DeadReferenceError):
        settings.volume = 2


def test_sync_model_validate_assignment_preserves_live_state(sw: Syncwave) -> None:
    class StrictModel(SyncModel):
        model_config = ConfigDict(validate_assignment=True)
        count: int = 0
        tags: SyncList[str] = SyncList()
        extra_item: SyncList[int] | int = 0

        @field_validator("tags")
        @classmethod
        def no_forbidden_tag(cls, v: SyncList[str]) -> SyncList[str]:
            if "forbidden" in v:
                raise ValueError("forbidden tag")
            return v

        @field_validator("extra_item")
        @classmethod
        def no_negative_list(cls, v: SyncList[int] | int) -> SyncList[int] | int:
            if isinstance(v, SyncList) and any(x < 0 for x in v):
                raise ValueError("negative item")
            return v

    m = sw.create_store(StrictModel, name="strict")
    tags_ref = m.tags
    m.count = 3
    m.tags = ["x"]  # ty: ignore[invalid-assignment]
    assert m.sync_live
    assert tags_ref.sync_live
    assert list(tags_ref) == ["x"]

    # A rejected reactive field assignment must not mutate the existing live ref.
    with pytest.raises(ValidationError, match="forbidden tag"):
        m.tags = ["forbidden"]  # ty: ignore[invalid-assignment]
    assert m.sync_live
    assert tags_ref.sync_live
    assert list(tags_ref) == ["x"]

    # Union field: valid switch works, rejected switch does not kill the live branch.
    m.extra_item = [1, 2]  # ty: ignore[invalid-assignment]
    union_ref = m.extra_item
    assert isinstance(union_ref, SyncList)
    assert union_ref.sync_live
    with pytest.raises(ValidationError, match="negative item"):
        m.extra_item = [-1]  # ty: ignore[invalid-assignment]
    assert union_ref.sync_live
    assert list(union_ref) == [1, 2]

    # Cross-field model_validator: multi-field store replacement succeeds via _update.
    class Range(SyncModel):
        model_config = ConfigDict(validate_assignment=True)
        start: int = 0
        end: int = 10

        @model_validator(mode="after")
        def check_order(self) -> Self:
            if self.start > self.end:
                raise ValueError("start must be <= end")
            return self

    r = sw.create_store(Range, name="range")
    sw["range"] = Range(start=20, end=30)
    assert (r.start, r.end) == (20, 30)
    assert r.sync_live
    with pytest.raises(ValidationError, match="start must be <= end"):
        r.start = 50
    assert r.start == 20

    # @sync_dataclass with validate_assignment=True keeps live state across failures.
    @sync_dataclass(config=ConfigDict(validate_assignment=True))
    class StrictDC:
        val: int = 0
        tags: SyncList[str] = field(default_factory=SyncList)

    dc: Any = sw.create_store(StrictDC, name="strict_dc")
    dc_tags = dc.tags
    dc.val = 5
    dc.tags = ["ok"]
    assert dc.sync_live
    assert dc_tags.sync_live
    assert list(dc_tags) == ["ok"]
    with pytest.raises(ValidationError):
        dc.val = "bad"
    assert dc.sync_live
    assert dc.val == 5


def test_validate_assignment_transforming_field_validators(sw: Syncwave) -> None:
    class Normalized(SyncModel):
        model_config = ConfigDict(validate_assignment=True)
        label: str = ""
        tags: SyncList[str] = SyncList()
        payload: SyncList[str] | int = 0
        _cache: str = "init"

        @field_validator("label")
        @classmethod
        def normalize_label(cls, v: str) -> str:
            return v.strip().lower()

        @field_validator("tags", mode="before")
        @classmethod
        def normalize_tags(cls, v: Any) -> Any:
            if isinstance(v, (list, SyncList)):
                return [s.strip().lower() if isinstance(s, str) else s for s in v]
            return v

        @field_validator("payload", mode="before")
        @classmethod
        def normalize_payload(cls, v: Any) -> Any:
            if isinstance(v, (list, SyncList)):
                return [s.strip().lower() if isinstance(s, str) else s for s in v]
            return v

    m = sw.create_store(Normalized, name="norm")
    tags_ref = m.tags

    # Non-reactive and fixed reactive fields keep post-validator transformations.
    m.label = "  Hello  "
    m.tags = ["  Python ", " JSON "]  # ty: ignore[invalid-assignment]
    assert m.label == "hello"
    assert m.tags is tags_ref
    assert tags_ref.sync_live
    assert list(tags_ref) == ["python", "json"]

    # Union field: branch switch and same-branch update both keep transformations.
    m.payload = ["  A ", " B "]
    payload_ref = m.payload
    assert isinstance(payload_ref, SyncList)
    assert payload_ref.sync_live
    assert list(payload_ref) == ["a", "b"]

    m.payload = ["  C "]
    assert m.payload is payload_ref
    assert payload_ref.sync_live
    assert list(payload_ref) == ["c"]

    # Non-model private attribute assignment still works under validate_assignment.
    m._cache = "updated"
    assert m._cache == "updated"

    assert json.loads(io.read_json(sw.root_path / "norm.json")) == {
        "label": "hello",
        "tags": ["python", "json"],
        "payload": ["c"],
    }

    # Same for @sync_dataclass with validate_assignment=True.
    @sync_dataclass(config=ConfigDict(validate_assignment=True))
    class NormalizedDC:
        tags: SyncList[str] = field(default_factory=SyncList)

        @field_validator("tags", mode="before")
        @classmethod
        def normalize_tags(cls, v: Any) -> Any:
            if isinstance(v, (list, SyncList)):
                return [s.strip().lower() if isinstance(s, str) else s for s in v]
            return v

    dc: Any = sw.create_store(NormalizedDC, name="norm_dc")
    dc_tags = dc.tags
    dc.tags = ["  One ", " Two "]
    assert dc.sync_live
    assert dc_tags.sync_live
    assert list(dc_tags) == ["one", "two"]
    assert json.loads(io.read_json(sw.root_path / "norm_dc.json")) == {
        "tags": ["one", "two"]
    }


def test_dead_model_and_dataclass_eq_and_repr(sw: Syncwave) -> None:
    class M(SyncModel):
        x: int = 1

    @sync_dataclass
    class D:
        x: int = 1

    @sync_dataclass
    class EmptyD:
        pass

    @sync_dataclass(eq=False)
    class NoEqD:
        x: int = 1

    m = sw.create_store(M, name="m")
    d: Any = sw.create_store(D, name="d")
    empty_d: Any = sw.create_store(EmptyD, name="empty_d")
    no_eq_d: Any = sw.create_store(NoEqD, name="no_eq_d")

    assert m == M(x=1)
    assert M(x=1) == m
    assert d == D(x=1)
    assert D(x=1) == d
    assert empty_d == EmptyD()
    assert no_eq_d == no_eq_d

    del sw["m"]
    del sw["d"]
    del sw["empty_d"]
    del sw["no_eq_d"]

    # Dead __repr__ works cleanly on both SyncModel and @sync_dataclass.
    assert "(dead)" in repr(m)
    assert "x=1" in repr(d)
    assert "(dead)" in repr(d)

    # Dead __eq__ raises DeadReferenceError in every direction.
    for left, right in [
        (m, M(x=1)),
        (M(x=1), m),
        (m, m),
        (m, "other"),
        (d, D(x=1)),
        (D(x=1), d),
        (d, d),
        (d, "other"),
        (empty_d, EmptyD()),
        (no_eq_d, no_eq_d),
    ]:
        with pytest.raises(DeadReferenceError):
            _ = left == right


def test_extra_allow_rejected_on_reactive_models(sw: Syncwave) -> None:
    with pytest.raises(TypeError, match="extra='allow'"):

        class ExtraConfig(SyncModel):
            model_config = ConfigDict(extra="allow")
            x: int = 1

    with pytest.raises(TypeError, match="extra='allow'"):

        class ExtraKwarg(SyncModel, extra="allow"):
            x: int = 1

    with pytest.raises(TypeError, match="extra='allow'"):

        @sync_dataclass(config=ConfigDict(extra="allow"))
        class ExtraDC:
            x: int = 1

    # Non-reactive BaseModel with extra="allow" still works (copied on read/write).
    class PlainExtra(BaseModel):
        model_config = ConfigDict(extra="allow")
        x: int = 1

    val = sw.create_store(PlainExtra, name="plain_extra", default={"x": 1, "y": [1, 2]})
    assert val.model_extra == {"y": [1, 2]}
    assert val.model_extra is not None
    val.model_extra["y"].append(3)
    assert sw["plain_extra"].model_extra == {"y": [1, 2]}


def test_sync_model_private_and_non_field_attrs(sw: Syncwave) -> None:
    class ModelWithMeta(SyncModel):
        value: int = 1
        _cache: str = "init"

    m = sw.create_store(ModelWithMeta, name="meta")
    m._cache = "updated"
    assert m._cache == "updated"
    del m._cache


def test_store_decorator_collection_wrapping_and_errors(sw: Syncwave) -> None:
    # Auto without key -> SyncList[Customer].
    @sw.store(name="customers_list")
    class Customer(SyncModel):
        name: str
        age: int

    customers = sw["customers_list"]
    assert isinstance(customers, SyncList)
    customers.append(Customer(name="Alice", age=25))
    assert customers[0].name == "Alice"

    # Auto with key field -> SyncDict[int, User].
    @sw.store(name="users_dict")
    class User(SyncModel):
        key: int
        name: str

    users = sw["users_dict"]
    assert isinstance(users, SyncDict)
    users[1] = {"key": 1, "name": "Bob"}
    assert users[1].name == "Bob"

    # Explicit collections: SyncList, SyncDict, SyncDict[int], None.
    @sw.store(name="explicit_list", collection=SyncList)
    class KeyedAsList(SyncModel):
        key: str

    assert isinstance(sw["explicit_list"], SyncList)

    @sw.store(name="explicit_dict", collection=SyncDict)
    class PlainAsDict(SyncModel):
        name: str

    sw["explicit_dict"]["k"] = {"name": "v"}
    assert sw["explicit_dict"]["k"].name == "v"

    @sw.store(name="explicit_int_dict", collection=SyncDict[int])  # type: ignore[type-arg]
    class PlainAsIntDict(SyncModel):
        name: str

    sw["explicit_int_dict"][7] = {"name": "seven"}
    assert sw["explicit_int_dict"][7].name == "seven"

    @sw.store(name="single", collection=None, default={"debug": True})
    class AppConfig(SyncModel):
        debug: bool

    assert isinstance(sw["single"], AppConfig)
    assert sw["single"].debug is True

    # Invalid collection arguments.
    with pytest.raises(ValueError, match="SyncSet"):

        @sw.store(name="bad_set", collection=SyncSet)  # ty: ignore[invalid-argument-type]
        class S(SyncModel):
            x: int = 1

    with pytest.raises(ValueError, match="must be `SyncDict`"):

        @sw.store(name="bad_col", collection=list)  # ty: ignore[invalid-argument-type]
        class L(SyncModel):
            x: int = 1

    with pytest.raises(TypeError, match="takes no type arguments"):

        @sw.store(name="bad_list_arg", collection=SyncList[int])  # ty: ignore[invalid-argument-type]
        class LA(SyncModel):
            x: int = 1

    with pytest.raises(TypeError, match="takes only the key type"):

        @sw.store(name="bad_dict_args", collection=SyncDict[int, str])  # ty: ignore[invalid-argument-type]
        class DA(SyncModel):
            x: int = 1

    # Invalid targets passed to @sw.store.
    with pytest.raises(TypeError, match="Expected a class"):
        sw.store(name="not_cls")(123)  # ty: ignore[invalid-argument-type]

    with pytest.raises(TypeError, match="Use a `SyncModel`"):

        @sw.store(name="plain_bm")  # ty: ignore[invalid-argument-type]
        class PlainBM(BaseModel):
            x: int = 1

    with pytest.raises(TypeError, match="Use `@sync_dataclass` instead of a Pydantic"):

        @sw.store(name="plain_pdc")
        @py_dataclass
        class PlainPDC:
            x: int = 1

    with pytest.raises(TypeError, match="Use `@sync_dataclass` instead of a standard"):

        @sw.store(name="plain_dc")
        @dataclass
        class PlainDC:
            x: int = 1

    with pytest.raises(TypeError, match="Expected a `SyncModel`"):

        @sw.store(name="plain_cls")  # ty: ignore[invalid-argument-type]
        class PlainCls:
            pass

    # Duplicate store name on @sw.store.
    with pytest.raises(ValueError, match="already exists"):
        sw.store(name="single")


def test_sync_root_direct_and_decorator(sw: Syncwave) -> None:
    @sw.store(name="locale", default="en-US")
    class Locale(SyncRoot[str]):
        pass

    locale = sw["locale"]
    assert isinstance(locale, Locale)
    assert locale.root == "en-US"
    locale.root = "fr-CA"
    assert json.loads(io.read_json(sw.root_path / "locale.json")) == "fr-CA"

    direct = sw.create_store(SyncRoot[int], name="num", default=5)
    direct.root = 9
    assert json.loads(io.read_json(sw.root_path / "num.json")) == 9


def test_sync_dataclass_features_and_restrictions(sw: Syncwave) -> None:
    @sync_dataclass
    class Point:
        x: int = 0
        y: int = 0
        tags: SyncList[str] = field(default_factory=SyncList)

    assert is_sync_dataclass(Point)
    assert not is_sync_dataclass(int)

    points = sw.create_store(SyncList[Point], name="points")
    points.append(Point(x=1, y=2))
    pt = points[0]
    pt.x = 10
    pt.tags.append("origin")
    assert pt.x == 10
    assert list(pt.tags) == ["origin"]
    assert "(live)" in repr(pt)
    assert json.loads(io.read_json(sw.root_path / "points.json")) == [
        {"x": 10, "y": 2, "tags": ["origin"]}
    ]

    with pytest.raises(AttributeError, match="Cannot delete field"):
        del pt.x

    # Options: order, kw_only, repr=False, config=ConfigDict(validate_assignment=True).
    @sync_dataclass(
        order=True,
        kw_only=True,
        repr=False,
        config=ConfigDict(validate_assignment=True),
    )
    class Ordered:
        val: int = 0

    assert is_sync_dataclass(Ordered)
    assert Ordered(val=1) < Ordered(val=2)
    ordered: Any = sw.create_store(Ordered, name="ordered")
    ordered.val = 5
    assert ordered.val == 5
    assert ordered.sync_live
    assert "Ordered" in repr(ordered)

    # Subclass an existing dataclass (and a @sync_dataclass) to make it reactive.
    @dataclass
    class BasePt:
        x: int = 0

    @sync_dataclass
    class ReactivePt(BasePt):
        y: int = 0

    @sync_dataclass
    class ReactivePt3D(ReactivePt):
        z: int = 0

    assert is_sync_dataclass(ReactivePt)
    assert is_sync_dataclass(ReactivePt3D)
    rpt: Any = sw.create_store(ReactivePt3D, name="rpt")
    rpt.x = 3
    assert rpt.x == 3
    # Store-level replacement updates the reactive dataclass in place.
    sw["rpt"] = ReactivePt3D(x=9, y=8, z=7)
    assert (rpt.x, rpt.y, rpt.z) == (9, 8, 7)
    assert rpt.sync_live

    # Plain BaseModel (without reactive fields) works as a non-reactive store.
    class PlainUser(BaseModel):
        name: str = "Alice"

    user = sw.create_store(PlainUser, name="plain_user")
    assert user == PlainUser(name="Alice")
    user.name = "MutatedCopy"
    assert sw["plain_user"].name == "Alice"

    # Undecorated subclass of a @sync_dataclass is rejected.
    @dataclass
    class ForgotDecorator(Point):
        z: int = 0

    with pytest.raises(TypeError, match="Decorate"):
        sw.create_store(ForgotDecorator, name="forgot")

    # Standard dataclass without reactive fields works as a plain non-reactive store.
    @dataclass
    class PlainItem:
        label: str = "ok"

    item = sw.create_store(PlainItem, name="plain_item", default={"label": "hi"})
    assert item.label == "hi"

    # Forbidden sync_dataclass options and targets.
    with pytest.raises(TypeError, match="unsafe_hash=True"):
        sync_dataclass(unsafe_hash=True)  # type: ignore[call-overload]
    with pytest.raises(TypeError, match="frozen=True"):
        sync_dataclass(frozen=True)  # type: ignore[call-overload]
    with pytest.raises(TypeError, match="slots=True"):
        sync_dataclass(slots=True)  # type: ignore[call-overload]
    with pytest.raises(TypeError, match="must decorate a class"):
        sync_dataclass(123)  # type: ignore[call-overload]
    with pytest.raises(TypeError, match="cannot decorate a `BaseModel`"):

        @sync_dataclass
        class BM(BaseModel):
            x: int = 1

    with pytest.raises(TypeError, match="already a dataclass"):
        sync_dataclass(BasePt)
    with pytest.raises(TypeError, match="slotted class"):

        @sync_dataclass
        class Slotted:
            __slots__ = ("x",)
            x: int


def test_model_restrictions_and_recursive_models(sw: Syncwave) -> None:
    # Frozen SyncModel rejected at class definition.
    with pytest.raises(TypeError, match="Frozen model"):

        class FrozenModel(SyncModel):
            model_config = ConfigDict(frozen=True)
            x: int = 1

    # Frozen field rejected.
    with pytest.raises(TypeError, match="frozen fields"):

        class FrozenField(SyncModel):
            x: int = Field(default=1, frozen=True)

    # Invalid default rejected eagerly.
    with pytest.raises(ValueError, match="Default value"):

        class BadDefault(SyncModel):
            x: int = "nope"  # ty: ignore[invalid-assignment]

    # Discriminated union on model field (both string and Discriminator object).
    class Cat(SyncModel):
        kind: Literal["cat"] = "cat"
        meows: int = 1

    class Dog(SyncModel):
        kind: Literal["dog"] = "dog"
        barks: int = 2

    class Owner(SyncModel):
        pet: Annotated[Cat | Dog, Field(discriminator="kind")] = Field(
            default_factory=Cat
        )
        backup: Annotated[Cat | Dog, Field(discriminator=Discriminator("kind"))] = (
            Field(default_factory=Dog)
        )

    owner = sw.create_store(Owner, name="owner")
    assert isinstance(owner.pet, Cat)
    cat_ref = owner.pet
    owner.pet = {"kind": "dog", "barks": 5}  # ty: ignore[invalid-assignment]
    assert cat_ref.sync_state is SyncState.DEAD
    assert isinstance(owner.pet, Dog)
    assert owner.pet.barks == 5

    # Recursive model rebuilt automatically by create_store (no manual rebuild).
    class Node(SyncModel):
        name: str
        children: SyncList[Node] = SyncList()

    root = sw.create_store(Node, name="tree", default={"name": "root"})
    root.children.append({"name": "leaf"})  # ty: ignore[invalid-argument-type]
    assert root.children[0].name == "leaf"
    assert root.children[0].sync_live

    # Recursive @sync_dataclass rebuilt automatically by create_store.
    @sync_dataclass
    class DcNode:
        name: str
        child: DcNode | None = None

    dc_root: Any = sw.create_store(DcNode, name="dc_tree", default={"name": "root"})
    dc_root.child = {"name": "sub"}
    dc_child = sw["dc_tree"].child
    assert dc_child.name == "sub"
    assert dc_child.sync_live
