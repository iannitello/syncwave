from __future__ import annotations

import contextlib
from copy import deepcopy
from dataclasses import dataclass, field, fields
from inspect import isclass
from typing import (
    TYPE_CHECKING,
    Any,
    Final,
    Generic,
    Self,
    TypeGuard,
    TypeVar,
    overload,
)
from typing_extensions import TypeIs, dataclass_transform

from pydantic import BaseModel, GetCoreSchemaHandler as Handler, RootModel, TypeAdapter
from pydantic.dataclasses import dataclass as py_dataclass, is_pydantic_dataclass
from pydantic.errors import PydanticUndefinedAnnotation
from pydantic.fields import Field, PrivateAttr
from pydantic.root_model import RootModelRootType
from pydantic_core import core_schema as cs

from .errors import DeadReferenceError, unreachable
from .ownership import detach, ingest
from .reactive import (
    Context,
    Reactive,
    ReactiveLike,
    StoreRef,
    SyncState,
    UnionCtx,
    dead_guard,
    is_reactive,
    is_reactive_cls,
    mut_reactive_op,
    reactive_op,
    union_key,
)

__all__ = ["SyncModel", "SyncRoot", "is_sync_dataclass", "sync_dataclass"]


@dataclass(frozen=True)
class SyncModelCtx(Context):
    tp: type[SyncModelLike]
    fields_ctx: dict[str, Context | UnionCtx]
    fields_type_adapter: dict[str, TypeAdapter[Any]]
    validate_assignment: bool = False


class SyncModel(BaseModel, Reactive[SyncModelCtx], _syncwave=True):
    """The reactive counterpart of `pydantic.BaseModel`.

    Subclass it instead of `BaseModel`, everything from Pydantic still works. When
    live, assigning a field is validated and written to the JSON file, and changes to
    the file are applied in place. Created directly, an instance is inert and acts like
    a regular Pydantic model.

    Example:
    ```python
    from syncwave import SyncList, SyncModel, Syncwave

    syncwave = Syncwave()


    class Settings(SyncModel):
        volume: int = 8
        recent_files: SyncList[str] = SyncList()


    settings = syncwave.create_store(Settings, name="settings")
    settings.volume = 7  # written to settings.json
    settings.recent_files.append("notes.txt")  # written too
    print(settings.recent_files)
    # > ['notes.txt']
    ```

    ---

    Abstract: Usage Documentation
        [The `SyncModel` Class](https://syncwave.dev/usage/models/#the-syncmodel-class)

    """

    __syncwave_ctx__: SyncModelCtx

    @classmethod
    def __get_pydantic_core_schema__(cls, src: Any, handler: Handler) -> cs.CoreSchema:
        return cs.no_info_after_validator_function(dead_guard, handler(src))

    @classmethod
    def __pydantic_on_complete__(cls) -> None:
        if cls.__module__ == __name__:
            return

        _eager_validate(cls)
        super().__pydantic_on_complete__()

    def __syncwave_init__(self, sref: StoreRef, ctx: SyncModelCtx) -> None:
        _init(self, sref, ctx)

    def __syncwave_kill__(self) -> None:
        _kill(self)

    def __syncwave_update__(self, new: Self) -> None:
        _update(self, new)

    if not TYPE_CHECKING:

        def __getattribute__(self, name: str) -> Any:
            return _getattribute(self, name)

        @mut_reactive_op(inert_fn=BaseModel.__setattr__)
        def __setattr__(self, name: str, value: Any) -> None:
            _setattr(self, name, value, BaseModel.__setattr__)

    @mut_reactive_op(inert_fn=BaseModel.__delattr__)
    def __delattr__(self, name: str) -> None:
        _delattr(self, name, BaseModel.__delattr__)

    def __repr__(self) -> str:
        return f"<{BaseModel.__repr__(self)} ({self.__syncwave_state__.value})>"

    @reactive_op()
    def __copy__(self) -> Self:
        shallow = BaseModel.__copy__(self)
        for name in _LIVE_ATTRS:
            shallow.__dict__.pop(name, None)
        _detach_fields(self, shallow)
        return shallow

    @reactive_op()
    def __deepcopy__(self, memo: dict[int, Any] | None = None) -> Self:
        shallow = BaseModel.__copy__(self)
        for name in _LIVE_ATTRS:
            shallow.__dict__.pop(name, None)
        return BaseModel.__deepcopy__(shallow, memo)

    @reactive_op()
    def __eq__(self, other: object) -> bool:
        if is_reactive(other):
            dead_guard(other)
        return BaseModel.__eq__(self, other)

    __hash__ = None


class SyncRoot(SyncModel, RootModel, Generic[RootModelRootType], _syncwave=True):
    """The reactive counterpart of `pydantic.RootModel`.

    A `SyncModel` holding a single value in its `root` field. The JSON file holds the
    bare value.

    Example:
    ```python
    from syncwave import SyncRoot, Syncwave

    syncwave = Syncwave()


    class Locale(SyncRoot[str]): ...


    locale = syncwave.create_store(Locale, name="locale")
    locale.root = "en-US"  # written to locale.json as "en-US"
    ```

    ---

    Abstract: Usage Documentation
        [Single Values with `SyncRoot`](https://syncwave.dev/usage/models/#single-values-with-syncroot)

    """


if TYPE_CHECKING:
    from collections.abc import Callable as F
    from typing import ClassVar, Literal, Protocol

    from pydantic import ConfigDict
    from pydantic.dataclasses import PydanticDataclass

    class SyncDataclass(PydanticDataclass, ReactiveLike[SyncModelCtx], Protocol):
        __syncwave_dc_base_setattr__: ClassVar[FSet]
        __syncwave_dc_base_delattr__: ClassVar[FDel]
        __syncwave_dc_base_eq__: ClassVar[FEq]

    ModelLike = BaseModel | PydanticDataclass
    SyncModelLike = SyncModel | SyncDataclass

    FSet = F[[SyncModelLike, str, Any], None]
    FDel = F[[SyncModelLike, str], None]
    FEq = F[[SyncModelLike, Any], bool]


def is_model_like(cls: type[Any]) -> TypeIs[type[ModelLike]]:
    # assumes `cls` is a class (called from trusted code)
    is_base_model = issubclass(cls, BaseModel) and cls is not BaseModel
    return is_base_model or is_pydantic_dataclass(cls)


T = TypeVar("T")


@overload
def sync_dataclass(
    *,
    init: Literal[False] = False,
    repr: bool = True,
    eq: bool = True,
    order: bool = False,
    unsafe_hash: Literal[False] = False,
    frozen: Literal[False] = False,
    config: ConfigDict | type[object] | None = None,
    kw_only: bool = False,
    slots: Literal[False] = False,
) -> F[[type[T]], type[SyncDataclass]]: ...
@overload
def sync_dataclass(
    _cls: type[T],
    *,
    init: Literal[False] = False,
    repr: bool = True,
    eq: bool = True,
    order: bool = False,
    unsafe_hash: Literal[False] = False,
    frozen: Literal[False] = False,
    config: ConfigDict | type[object] | None = None,
    kw_only: bool = False,
    slots: Literal[False] = False,
) -> type[SyncDataclass]: ...
@dataclass_transform(field_specifiers=(field, Field, PrivateAttr))
def sync_dataclass(
    _cls: type[T] | None = None,
    *,
    init: Literal[False] = False,
    repr: bool = True,  # ruff: ignore[builtin-parameter-shadowing]
    eq: bool = True,
    order: bool = False,
    unsafe_hash: Literal[False] = False,
    frozen: Literal[False] = False,
    config: ConfigDict | type[object] | None = None,
    kw_only: bool = False,
    slots: Literal[False] = False,
) -> F[[type[T]], type[SyncDataclass]] | type[SyncDataclass]:
    """Make a reactive Pydantic dataclass.

    Applies `pydantic.dataclasses.dataclass` and makes the class reactive, like a
    `SyncModel`. The class doesn't inherit from `Reactive`: check it with
    `is_sync_dataclass`. To make an existing dataclass reactive, subclass it.

    Example:
    ```python
    from dataclasses import field

    from syncwave import SyncList, Syncwave, sync_dataclass

    syncwave = Syncwave()


    @sync_dataclass
    class Point:
        x: int = 0
        y: int = 0
        tags: SyncList[str] = field(default_factory=SyncList)


    points = syncwave.create_store(SyncList[Point], name="points")
    points.append(Point(x=1, y=2))
    points[0].x = 3  # written to points.json
    ```

    ---

    Abstract: Usage Documentation
        [Reactive Dataclasses](https://syncwave.dev/usage/models/#reactive-dataclasses)

    Args:
        _cls: The class to decorate. Omit it to pass options: `@sync_dataclass(...)`.
        init: Must be `False`, as for `pydantic.dataclasses.dataclass`.
        repr: Whether to generate `__repr__`.
        eq: Whether to generate `__eq__`.
        order: Whether to generate the comparison methods.
        unsafe_hash: Must be `False`: reactive objects are mutable, so never hashable.
        frozen: Must be `False`: a frozen dataclass cannot change, so it cannot sync.
        config: The Pydantic config.
        kw_only: Whether the `__init__` parameters are keyword-only.
        slots: Must be `False`: reactive objects need a `__dict__`.

    Returns:
        The decorated class, or a decorator if `_cls` is omitted. `SyncDataclass` is
        a typing protocol and is not exported at runtime.

    """
    if unsafe_hash:
        raise TypeError("`unsafe_hash=True` is not supported.")
    if frozen:
        raise TypeError("`frozen=True` is not supported.")
    if slots:
        raise TypeError("`slots=True` is not supported.")

    def decorate(cls: type[T]) -> type[SyncDataclass]:
        if not isclass(cls):
            raise TypeError("`@sync_dataclass` must decorate a class.")
        if issubclass(cls, BaseModel):
            raise TypeError("`@sync_dataclass` cannot decorate a `BaseModel`.")
        if "__dataclass_fields__" in cls.__dict__:
            name = cls.__qualname__
            raise TypeError(
                f"`{name}` is already a dataclass. Remove the other decorator, or "
                f"subclass `{name}` to make a reactive version of it."
            )
        if "__slots__" in cls.__dict__:
            raise TypeError("`@sync_dataclass` cannot decorate a slotted class.")

        cs = SyncModel.__dict__["__get_pydantic_core_schema__"]
        cls.__get_pydantic_core_schema__ = cs  # ty: ignore[invalid-assignment]

        dc = py_dataclass(
            init=init,
            repr=repr,
            eq=eq,
            order=order,
            unsafe_hash=False,
            # frozen=False,  # may raise an unnecessary warning if set explicitly
            config=config,
            kw_only=kw_only,
            slots=False,
        )(cls)

        def get_dc_base_fn(fn_name: str) -> F:
            if fn_name in dc.__dict__:
                return dc.__dict__[fn_name]
            sw_attr = f"__syncwave_dc_base_{fn_name.strip('_')}__"
            if (fn := getattr(dc, sw_attr, None)) is not None:
                return fn
            return getattr(dc, fn_name)

        dc.__syncwave_dc_base_setattr__ = (b_setattr := get_dc_base_fn("__setattr__"))
        dc.__syncwave_dc_base_delattr__ = (b_delattr := get_dc_base_fn("__delattr__"))
        dc.__syncwave_dc_base_eq__ = (b_eq := get_dc_base_fn("__eq__"))

        def update_(self: SyncDataclass, new: SyncDataclass) -> None:
            _update(self, new)

        @mut_reactive_op(inert_fn=b_setattr)
        def setattr_(self: SyncDataclass, name: str, value: Any) -> None:
            _setattr(self, name, value, b_setattr)

        @mut_reactive_op(inert_fn=b_delattr)
        def delattr_(self: SyncDataclass, name: str) -> None:
            _delattr(self, name, b_delattr)

        @reactive_op()
        def eq_(self: SyncDataclass, other: Any) -> bool:
            if is_reactive(other):
                dead_guard(other)
            return b_eq(self, other)

        @reactive_op()
        def _copy(self: SyncDataclass) -> SyncDataclass:
            new = object.__new__(type(self))
            data = {k: v for k, v in self.__dict__.items() if k not in _LIVE_ATTRS}
            new.__dict__.update(data)
            _detach_fields(self, new)
            return new

        @reactive_op()
        def _deepcopy(self: SyncDataclass, memo: dict[int, Any]) -> SyncDataclass:
            new = object.__new__(type(self))
            data = {k: v for k, v in self.__dict__.items() if k not in _LIVE_ATTRS}
            new.__dict__.update(deepcopy(data, memo))
            return new

        dc.__syncwave_is_reactive__ = True
        dc.__syncwave_state__ = SyncState.INERT
        dc.sync_live = Reactive.__dict__["sync_live"]
        dc.sync_state = Reactive.__dict__["sync_state"]
        dc.__syncwave_init__ = _init
        dc.__syncwave_kill__ = _kill
        dc.__syncwave_update__ = update_
        dc.__getattribute__ = _getattribute
        dc.__setattr__ = setattr_
        dc.__delattr__ = delattr_
        dc.__eq__ = eq_
        dc.__copy__ = _copy
        dc.__deepcopy__ = _deepcopy
        if repr:
            base_repr = dc.__dict__["__repr__"]

            def _repr(self: SyncDataclass) -> str:
                if self.__syncwave_state__ is SyncState.DEAD:
                    __dict__ = object.__getattribute__(self, "__dict__")
                    args = ", ".join(
                        f"{f.name}={__dict__[f.name]!r}"
                        for f in fields(self)
                        if f.repr and f.name in __dict__
                    )
                    return f"<{type(self).__qualname__}({args}) (dead)>"
                return f"<{base_repr(self)} ({self.__syncwave_state__.value})>"

            dc.__repr__ = _repr
        dc.__hash__ = None

        if dc.__pydantic_complete__:
            _eager_validate(dc)
        return dc

    return decorate if _cls is None else decorate(_cls)


def is_sync_dataclass(cls: type[Any], /) -> TypeIs[type[SyncDataclass]]:
    """Check whether a class is a reactive dataclass, made with `sync_dataclass`.

    ---

    Abstract: Usage Documentation
        [Reactive Dataclasses](https://syncwave.dev/usage/models/#reactive-dataclasses)

    Args:
        cls: The class to check.

    Returns:
        `True` if `cls` is a reactive dataclass, `False` otherwise.

    """
    return isclass(cls) and is_pydantic_dataclass(cls) and is_reactive_cls(cls)


def undecorated_guard(cls: type[Any]) -> None:
    # if a subclass of a SyncDataclass isn't itself decorated by `@sync_dataclass`
    if getattr(cls, "__syncwave_is_reactive__", False) and not is_reactive_cls(cls):
        raise TypeError(f"Decorate {cls.__qualname__} with `@sync_dataclass`.")


_MISSING: Final = object()
_LIVE_ATTRS: Final = ("__syncwave_state__", "__syncwave_sref__", "__syncwave_ctx__")


def _init(self: SyncModelLike, sref: StoreRef, ctx: SyncModelCtx) -> None:
    object.__setattr__(self, "__syncwave_state__", SyncState.LIVE)
    object.__setattr__(self, "__syncwave_sref__", sref)
    object.__setattr__(self, "__syncwave_ctx__", ctx)

    for name, field_ctx in ctx.fields_ctx.items():
        value = self.__dict__.get(name)

        # can be the case for a default value e.g. `SyncList[str] = []`
        if not _is_validated(value, field_ctx):
            ta = ctx.fields_type_adapter[name]
            value = self.__dict__[name] = ta.validate_python(value)

        # case 1: non-reactive content type
        # skipped since fields_ctx only contains reactive fields
        # case 2: fixed reactive content type
        if isinstance(field_ctx, Context):
            value.__syncwave_init__(sref, field_ctx)
        # case 3: union content type
        elif isinstance(field_ctx, UnionCtx):
            if is_reactive(value):
                value.__syncwave_init__(sref, field_ctx[union_key(value)])
        else:
            unreachable()


def _kill(self: SyncModelLike) -> None:
    object.__setattr__(self, "__syncwave_state__", SyncState.DEAD)
    for name in self.__syncwave_ctx__.fields_ctx:
        value = self.__dict__.get(name)
        if is_reactive(value):
            value.__syncwave_kill__()


def _update(self: SyncModelLike, new: SyncModelLike) -> None:
    ctx = self.__syncwave_ctx__

    for name in ctx.fields_type_adapter:
        field_ctx = ctx.fields_ctx.get(name)
        new_value = new.__dict__.get(name)

        # can be the case for a default value e.g. `SyncList[str] = []`
        if field_ctx is not None and not _is_validated(new_value, field_ctx):
            ta = ctx.fields_type_adapter[name]
            new_value = ta.validate_python(new_value)

        # case 1: non-reactive content type
        if field_ctx is None:
            self.__dict__[name] = new_value
        # case 2: fixed reactive content type
        elif isinstance(field_ctx, Context):
            old_value = self.__dict__[name]  # can't be None
            old_value.__syncwave_update__(new_value)
        # case 3: union content type
        elif isinstance(field_ctx, UnionCtx):
            old_value = self.__dict__.get(name)
            _setattr_union(self, name, old_value, new_value, field_ctx)
        else:
            unreachable()

    if isinstance(self, BaseModel) and isinstance(new, BaseModel):
        self.__pydantic_fields_set__.clear()
        self.__pydantic_fields_set__.update(new.__pydantic_fields_set__)


def _getattribute(self: SyncModelLike, name: str) -> Any:
    __dict__ = object.__getattribute__(self, "__dict__")
    ctx: SyncModelCtx | None = __dict__.get("__syncwave_ctx__")
    if ctx is not None:
        field_ta = ctx.fields_type_adapter.get(name)
        if field_ta is not None:
            with __dict__["__syncwave_sref__"].lock:
                d = object.__getattribute__(self, "__dict__")
                if d["__syncwave_state__"] is SyncState.DEAD:
                    raise DeadReferenceError(reference=self)
                value = d.get(name, _MISSING)
                if value is not _MISSING:
                    return detach(value, field_ta)
    return object.__getattribute__(self, name)


def _setattr(self: SyncModelLike, name: str, new_value: Any, b_setattr: FSet) -> None:
    ctx = self.__syncwave_ctx__

    field_ta = ctx.fields_type_adapter.get(name)
    # case for a non-model field
    if field_ta is None:
        # will still trigger `on_change` even though the field is not tracked
        if ctx.validate_assignment:
            _validated_setattr(self, name, new_value, b_setattr)
        else:
            b_setattr(self, name, new_value)
        return

    field_ctx = ctx.fields_ctx.get(name)
    new_value = ingest(new_value, field_ta)

    # case 1: non-reactive content type
    if field_ctx is None:
        if ctx.validate_assignment:
            _validated_setattr(self, name, new_value, b_setattr)
        else:
            b_setattr(self, name, new_value)
    # case 2: fixed reactive content type
    elif isinstance(field_ctx, Context):
        old_value = self.__dict__[name]  # can't be None
        if ctx.validate_assignment:
            validated = _validated_setattr(self, name, new_value, b_setattr)
            old_value.__syncwave_update__(validated)
            self.__dict__[name] = old_value
        else:
            old_value.__syncwave_update__(new_value)
            b_setattr(self, name, old_value)
    # case 3: union content type
    elif isinstance(field_ctx, UnionCtx):
        old_value = self.__dict__.get(name)
        if ctx.validate_assignment:
            validated = _validated_setattr(self, name, new_value, b_setattr)
            _setattr_union(self, name, old_value, validated, field_ctx)
        else:
            _setattr_union(self, name, old_value, new_value, field_ctx)
            b_setattr(self, name, self.__dict__[name])
    else:
        unreachable()


def _delattr(self: SyncModelLike, name: str, b_delattr: FDel) -> None:
    ctx = self.__syncwave_ctx__
    if name in ctx.fields_type_adapter:
        raise AttributeError(f"Cannot delete field `{name}` to keep the model in sync.")
    b_delattr(self, name)


def _setattr_union(
    self: SyncModelLike,
    f_name: str,
    old: Any,
    new: Any,
    u_ctx: UnionCtx,
) -> None:
    old_is_reactive = is_reactive(old)
    new_is_reactive = is_reactive(new)

    if old_is_reactive and new_is_reactive and union_key(old) == union_key(new):
        old.__syncwave_update__(new)
        self.__dict__[f_name] = old
    else:
        if old_is_reactive:
            old.__syncwave_kill__()
        if new_is_reactive:
            new.__syncwave_init__(self.__syncwave_sref__, u_ctx[union_key(new)])
        self.__dict__[f_name] = new


def _validated_setattr(
    self: SyncModelLike,
    name: str,
    new_value: Any,
    b_setattr: FSet,
) -> Any:
    # With `validate_assignment=True`, `b_setattr` runs Pydantic's validator again:
    # - For a reactive field, Pydantic produces a fresh inert copy.
    # - On a dataclass, `pydantic_core` also replaces `self.__dict__` with fields only,
    #   dropping `__syncwave_state__`, `__syncwave_sref__`, and `__syncwave_ctx__`.
    # - If a model after-validator raises, Pydantic may leave `self.__dict__[name]`
    #   mutated, so roll it back to keep the live model consistent with its store.
    live = {k: self.__dict__[k] for k in _LIVE_ATTRS}
    old_value = self.__dict__.get(name, _MISSING)
    is_base_model = isinstance(self, BaseModel)
    fields_set = self.__pydantic_fields_set__.copy() if is_base_model else None

    try:
        b_setattr(self, name, new_value)
    except BaseException:
        self.__dict__.update(live)
        if old_value is _MISSING:
            self.__dict__.pop(name, None)
        else:
            self.__dict__[name] = old_value
        if fields_set is not None and is_base_model:
            self.__pydantic_fields_set__.clear()
            self.__pydantic_fields_set__.update(fields_set)
        raise
    self.__dict__.update(live)
    return self.__dict__.get(name)


def _detach_fields(self: SyncModelLike, target: SyncModelLike) -> None:
    for name in type(self).__pydantic_fields__:
        if name in target.__dict__:
            target.__dict__[name] = getattr(self, name)


def _is_validated(value: Any, field_ctx: Context | UnionCtx) -> TypeGuard[ReactiveLike]:
    # Pydantic doesn't validate defaults: a `[]` default is not reactive, and a
    # `SyncList()` default doesn't know which union member it is.
    if not is_reactive(value):
        return False
    return not isinstance(field_ctx, UnionCtx) or union_key(value) in field_ctx


def _eager_validate(cls: type[SyncModelLike]) -> None:
    from .tp_validation import drill_tp
    # Validate a reactive class when it's defined, but ignore errors with unresolved
    # forwardref. `create_store` will re-validate and then an unresolved ref raises.

    with contextlib.suppress(PydanticUndefinedAnnotation):
        drill_tp(cls)
