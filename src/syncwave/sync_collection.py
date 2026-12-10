from __future__ import annotations

import operator
import sys
from abc import ABCMeta
from collections.abc import (
    Callable as F,
    Iterable,
    Iterator,
    Mapping,
    MutableMapping,
    MutableSequence,
    MutableSet,
    Set as AbstractSet,
)
from copy import deepcopy
from dataclasses import dataclass
from inspect import isclass
from types import GenericAlias
from typing import (
    TYPE_CHECKING,
    Any,
    Final,
    Generic,
    NoReturn,
    Self,
    SupportsIndex,
    TypeAlias,
    final,
    get_args,
    get_origin,
    overload,
)
from typing_extensions import TypeVar

from pydantic import GetCoreSchemaHandler as Handler, TypeAdapter
from pydantic_core import SchemaSerializer, core_schema as cs

from .errors import unreachable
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
    mut_reactive_op,
    reactive_op,
    union_key,
)

__all__ = ["SyncCollection", "SyncDict", "SyncList", "SyncSet"]

if TYPE_CHECKING:
    from _collections_abc import dict_items, dict_keys, dict_values

    from _typeshed import (
        SupportsKeysAndGetItem,
        SupportsRichComparison,
        SupportsRichComparisonT,
    )


_MISSING: Final = object()

T = TypeVar("T")
KT = TypeVar("KT", default=str)
VT = TypeVar("VT", bound=ReactiveLike | Any, default=Any)


@final
class SyncCollection(Reactive, metaclass=ABCMeta, _syncwave=True):
    """Virtual base class of `SyncDict`, `SyncList`, and `SyncSet`.

    Meant for `isinstance` and `issubclass` checks. It can't be instantiated or
    subclassed.

    Example:
    ```python
    from syncwave import SyncCollection, SyncList, Syncwave

    syncwave = Syncwave()
    sync_list = syncwave.create_store(SyncList[int], name="sync_list")

    print(isinstance(sync_list, SyncCollection))
    # > True
    print(issubclass(SyncList, SyncCollection))
    # > True
    ```

    ---

    Abstract: Usage Documentation
        [The `SyncCollection` Types](https://syncwave.dev/usage/collections/#the-synccollection-types)

    """

    def __init_subclass__(cls, /, **kwargs: Any) -> NoReturn:
        raise TypeError("SyncCollection cannot be subclassed.")

    def __new__(cls, *args: Any, **kwargs: Any) -> NoReturn:  # ruff: ignore[undocumented-public-method]
        raise TypeError("`SyncCollection` is a base class and cannot be instantiated.")

    def __syncwave_init__(self, sref: StoreRef, ctx: Context) -> None:
        raise NotImplementedError

    def __syncwave_kill__(self) -> None:
        raise NotImplementedError

    def __syncwave_update__(self, new: Any) -> None:
        raise NotImplementedError


def type_args(tp: Any, root: type[SyncDict | SyncList | SyncSet]) -> tuple[Any, ...]:
    # `get_args` for SyncCollection types, but works for `class Tags(SyncList[str])`.
    origin = get_origin(tp) or tp
    args = get_args(tp)

    if origin is root or not (isclass(origin) and issubclass(origin, root)):
        return args

    for base in origin.__dict__.get("__orig_bases__", origin.__bases__):
        base_origin = get_origin(base) or base
        if isclass(base_origin) and issubclass(base_origin, root):
            base_args = type_args(base, root)
            break
    else:
        return args

    # fills TypeVars left open
    tp_vars = tuple(dict.fromkeys(a for a in base_args if isinstance(a, TypeVar)))
    if not args:
        return () if tp_vars else base_args
    if not base_args:
        return args
    tp_name = origin.__qualname__
    if not tp_vars:
        raise TypeError(f"`{tp_name}` is not generic and cannot be subscripted.")
    if (len_a := len(args)) != (len_tpv := len(tp_vars)):
        raise TypeError(f"`{tp_name}` expects {len_tpv} type argument(s), got {len_a}.")
    substitutions = dict(zip(tp_vars, args, strict=True))
    return tuple(substitutions.get(a, a) for a in base_args)


@dataclass(frozen=True)
class SyncDictCtx(Context, Generic[KT, VT]):
    tp: type[SyncDict[Any, Any]]
    inner_ctx: Context | UnionCtx | None
    key_type_adapter: TypeAdapter[KT] | TypeAdapter[str]
    value_type_adapter: TypeAdapter[VT]


class SyncDict(MutableMapping[KT, VT], Reactive[SyncDictCtx[KT, VT]], _syncwave=True):
    """The reactive counterpart of `dict`.

    When live, every change is validated and written to the JSON file, and changes to
    the file are applied in place. Created directly, it's inert and acts like a `dict`
    (implements the `MutableMapping` interface, plus `reversed` and `copy`).

    Example:
    ```python
    from syncwave import SyncDict, Syncwave

    syncwave = Syncwave()
    sync_dict = syncwave.create_store(SyncDict[str, int], name="sync_dict")

    sync_dict["a"] = 1
    sync_dict["b"] = 2
    sync_dict["c"] = 3
    print(sync_dict)
    # > {'a': 1, 'b': 2, 'c': 3}
    print(list(sync_dict.items()))
    # > [('a', 1), ('b', 2), ('c', 3)]
    ```

    ---

    Abstract: Usage Documentation
        [SyncDict](https://syncwave.dev/usage/collections/#syncdict)

    """

    __data: dict[KT, VT]
    __syncwave_ctx__: SyncDictCtx[KT, VT]
    __syncwave_validated_as__: type[Self]
    __pydantic_serializer__: SchemaSerializer

    def __init__(
        self,
        data: Mapping[KT, VT] | Iterable[tuple[KT, VT]] = (),
        /,
        **kwargs: VT,
    ) -> None:
        """Create an inert `SyncDict`, with the same arguments as `dict`.

        Args:
            data: A mapping, or an iterable of key/value pairs.
            **kwargs: Additional entries.

        """
        self.__data = dict(data, **kwargs)

    @classmethod
    def __get_pydantic_core_schema__(cls, src: Any, handler: Handler) -> cs.CoreSchema:
        dict_schema = (
            handler.generate_schema(GenericAlias(dict, args))
            if (args := type_args(src, SyncDict))
            # a bare SyncDict is treated as SyncDict[str, Any]
            else handler.generate_schema(GenericAlias(dict, (str, Any)))
        )
        ser_schema = cs.wrap_serializer_function_ser_schema(
            _serializer_factory(cls, unwrap=cls.__data_unwrap), schema=dict_schema
        )
        return cs.no_info_wrap_validator_function(
            _validator_factory(src, new=cls.__new, unwrap=cls.__data_unwrap),
            dict_schema,
            serialization=ser_schema,
        )

    @classmethod
    def __new(cls, data: dict[KT, VT]) -> Self:
        self = object.__new__(cls)
        self.__data = data
        return self

    def __data_unwrap(self) -> dict[KT, VT]:
        return self.__data

    def __syncwave_init__(self, sref: StoreRef, ctx: SyncDictCtx[KT, VT]) -> None:
        self.__syncwave_state__ = SyncState.LIVE
        self.__syncwave_sref__ = sref
        self.__syncwave_ctx__ = ctx

        inner_ctx = ctx.inner_ctx
        # case 1: non-reactive content type
        if inner_ctx is None:
            pass
        # case 2: fixed reactive content type
        elif isinstance(inner_ctx, Context):
            for value in self.__data.values():
                value.__syncwave_init__(sref, inner_ctx)
        # case 3: union content type
        elif isinstance(inner_ctx, UnionCtx):
            for value in self.__data.values():
                if is_reactive(value):
                    value.__syncwave_init__(sref, inner_ctx[union_key(value)])
        else:
            unreachable()

    def __syncwave_kill__(self) -> None:
        self.__syncwave_state__ = SyncState.DEAD
        for value in self.__data.values():
            if is_reactive(value):
                value.__syncwave_kill__()

    def __syncwave_update__(self, new: Self) -> None:
        inner_ctx = self.__syncwave_ctx__.inner_ctx

        # case 1: non-reactive content type
        if inner_ctx is None:
            self.__data = new.__data
        # case 2: fixed reactive content type
        elif isinstance(inner_ctx, Context):
            old_keys, new_keys = set(self.__data.keys()), set(new.__data.keys())
            # items to add and update
            for key in new_keys:
                old_value, new_value = self.__data.get(key), new.__data[key]
                self.__setitem_reactive(key, old_value, new_value, inner_ctx)
            # items to remove
            for key in old_keys - new_keys:
                old_value = self.__data.pop(key)
                old_value.__syncwave_kill__()
        # case 3: union content type
        elif isinstance(inner_ctx, UnionCtx):
            old_keys, new_keys = set(self.__data.keys()), set(new.__data.keys())
            # items to add and update
            for key in new_keys:
                old_value, new_value = self.__data.get(key), new.__data[key]
                self.__setitem_union(key, old_value, new_value, inner_ctx)
            # items to remove
            for key in old_keys - new_keys:
                old_value = self.__data.pop(key)
                if is_reactive(old_value):
                    old_value.__syncwave_kill__()
        else:
            unreachable()

    @reactive_op(inert_fn=dict.__contains__, unwrap=__data_unwrap)
    def __contains__(self, key: KT, /) -> bool:
        return key in self.__data

    @reactive_op(inert_fn=dict.__getitem__, unwrap=__data_unwrap)
    def __getitem__(self, key: KT, /) -> VT:
        return detach(self.__data[key], self.__syncwave_ctx__.value_type_adapter)

    @mut_reactive_op(inert_fn=dict.__setitem__, unwrap=__data_unwrap)
    def __setitem__(self, key: KT, value: VT, /) -> None:
        ctx = self.__syncwave_ctx__
        new_key = ingest(key, ctx.key_type_adapter)
        new_value = ingest(value, ctx.value_type_adapter)
        self.__apply_setitem(new_key, new_value)

    @mut_reactive_op(inert_fn=dict.__delitem__, unwrap=__data_unwrap)
    def __delitem__(self, key: KT, /) -> None:
        old_value = self.__data.pop(key)
        if is_reactive(old_value):
            old_value.__syncwave_kill__()

    @reactive_op(inert_fn=dict.__iter__, unwrap=__data_unwrap)
    def __iter__(self) -> Iterator[KT]:
        # first convert to a list so the iterator is over a frozen object
        return iter(list(self.__data))

    @reactive_op(inert_fn=dict.__reversed__, unwrap=__data_unwrap)
    def __reversed__(self) -> Iterator[KT]:
        return iter(list(reversed(self.__data)))

    @reactive_op(inert_fn=dict.__len__, unwrap=__data_unwrap)
    def __len__(self) -> int:
        return len(self.__data)

    @reactive_op(inert_fn=dict.keys, unwrap=__data_unwrap)
    def keys(self) -> dict_keys[KT, VT]:
        """Return a set-like view of the dictionary's keys.

        When live, returns a snapshot view safe to iterate concurrently.
        """
        return dict.fromkeys(self.__data).keys()  # ty: ignore[invalid-explicit-return]

    @reactive_op(inert_fn=dict.items, unwrap=__data_unwrap)
    def items(self) -> dict_items[KT, VT]:
        """Return a set-like view of the dictionary's `(key, value)` pairs.

        When live, returns a snapshot view with non-reactive values detached.
        """
        ta = self.__syncwave_ctx__.value_type_adapter
        return {k: detach(v, ta) for k, v in self.__data.items()}.items()

    @reactive_op(inert_fn=dict.values, unwrap=__data_unwrap)
    def values(self) -> dict_values[KT, VT]:
        """Return a view of the dictionary's values.

        When live, returns a snapshot view with non-reactive values detached.
        """
        ta = self.__syncwave_ctx__.value_type_adapter
        return {k: detach(v, ta) for k, v in self.__data.items()}.values()

    @overload
    def get(self, key: KT, /) -> VT | None: ...
    @overload
    def get(self, key: KT, default: VT, /) -> VT: ...
    @overload
    def get(self, key: KT, default: T, /) -> VT | T: ...

    @reactive_op(inert_fn=dict.get, unwrap=__data_unwrap)
    def get(self, key: KT, default: Any = None, /) -> Any:  # ty:ignore[incompatible-method-override]
        """Return the value for `key` if it exists, else `default`."""
        if key in self.__data:
            return detach(self.__data[key], self.__syncwave_ctx__.value_type_adapter)
        return default

    @overload
    def pop(self, key: KT, /) -> VT: ...
    @overload
    def pop(self, key: KT, default: VT, /) -> VT: ...
    @overload
    def pop(self, key: KT, default: T, /) -> VT | T: ...

    @mut_reactive_op(inert_fn=dict.pop, unwrap=__data_unwrap)
    def pop(self, key: KT, default: Any = _MISSING, /) -> Any:
        """Remove `key` and return its value, or `default` if absent.

        When live, a popped reactive value is killed (`SyncState.DEAD`) before it is
        returned. Raises `KeyError` if `key` is absent and no `default` is given.
        """
        if key not in self.__data:
            if default is _MISSING:
                raise KeyError(key)
            return default

        value = self.__data.pop(key)
        if is_reactive(value):
            value.__syncwave_kill__()
        return value

    @mut_reactive_op(inert_fn=dict.popitem, unwrap=__data_unwrap)
    def popitem(self) -> tuple[KT, VT]:
        """Remove and return the last inserted `(key, value)` pair.

        When live, a popped reactive value is killed (`SyncState.DEAD`) before it is
        returned. Raises `KeyError` if the dictionary is empty.
        """
        key, value = self.__data.popitem()
        if is_reactive(value):
            value.__syncwave_kill__()
        return key, value

    @mut_reactive_op(inert_fn=dict.clear, unwrap=__data_unwrap)
    def clear(self) -> None:
        """Remove all items from the dictionary."""
        for value in self.__data.values():
            if is_reactive(value):
                value.__syncwave_kill__()
        self.__data.clear()

    @overload
    def update(self, m: SupportsKeysAndGetItem[KT, VT], /) -> None: ...
    @overload
    def update(self, m: SupportsKeysAndGetItem[str, VT], /, **kwargs: VT) -> None: ...
    @overload
    def update(self, m: Iterable[tuple[KT, VT]], /) -> None: ...
    @overload
    def update(self, m: Iterable[tuple[str, VT]], /, **kwargs: VT) -> None: ...
    @overload
    def update(self, **kwargs: VT) -> None: ...

    @mut_reactive_op(inert_fn=dict.update, unwrap=__data_unwrap)
    def update(self, m: Any = (), /, **kwargs: Any) -> None:
        """Update the dictionary with key/value pairs from `m` and `kwargs`.

        When live, all incoming entries are validated before any change is applied.
        """
        if isinstance(m, Mapping):
            pairs = [(k, m[k]) for k in m]
        elif hasattr(m, "keys"):
            pairs = [(k, m[k]) for k in m.keys()]  # ruff: ignore[in-dict-keys]
        else:
            pairs = list(m)
        if kwargs:
            pairs.extend(kwargs.items())

        ctx = self.__syncwave_ctx__
        ingested = [
            (ingest(k, ctx.key_type_adapter), ingest(v, ctx.value_type_adapter))
            for k, v in pairs
        ]
        for k, v in ingested:
            self.__apply_setitem(k, v)

    @overload
    def setdefault(self, key: KT, default: None = None, /) -> T | None: ...
    @overload
    def setdefault(self, key: KT, default: VT, /) -> VT: ...

    @mut_reactive_op(inert_fn=dict.setdefault, unwrap=__data_unwrap)
    def setdefault(self, key: KT, default: Any = None, /) -> Any:
        """Return `self[key]` if present, else insert `default` and return it."""
        ctx = self.__syncwave_ctx__
        if key in self.__data:
            return detach(self.__data[key], ctx.value_type_adapter)
        new_key = ingest(key, ctx.key_type_adapter)
        new_value = ingest(default, ctx.value_type_adapter)
        self.__apply_setitem(new_key, new_value)
        return detach(self.__data[new_key], ctx.value_type_adapter)

    def __str__(self) -> str:
        return str(self.__data)

    def __repr__(self) -> str:
        return f"<{self.__data!r} ({self.__syncwave_state__.value})>"

    @reactive_op()
    def __copy__(self) -> Self:
        return self.__new(dict(self.items()))

    @reactive_op()
    def __deepcopy__(self, memo: dict[int, Any]) -> Self:
        return self.__new(deepcopy(self.__data, memo))

    def copy(self) -> Self:
        """Return a shallow, inert copy of the dictionary."""
        return self.__copy__()

    @reactive_op()
    def __eq__(self, other: object, /) -> bool:
        if isinstance(other, dict):
            return self.__data == other
        if isinstance(other, SyncDict):
            return self.__data == dead_guard(other).__data
        return NotImplemented

    __hash__ = None

    def __apply_setitem(self, key: KT, new_value: VT) -> None:
        inner_ctx = self.__syncwave_ctx__.inner_ctx
        # case 1: non-reactive content type
        if inner_ctx is None:
            self.__data[key] = new_value
        # case 2: fixed reactive content type
        elif isinstance(inner_ctx, Context):
            old_value = self.__data.get(key)
            self.__setitem_reactive(key, old_value, new_value, inner_ctx)
        # case 3: union content type
        elif isinstance(inner_ctx, UnionCtx):
            old_value = self.__data.get(key)
            self.__setitem_union(key, old_value, new_value, inner_ctx)
        else:
            unreachable()

    def __setitem_reactive(self, k: KT, old: VT | None, new: VT, ctx: Context) -> None:
        if old is not None:
            old.__syncwave_update__(new)
        else:
            new.__syncwave_init__(self.__syncwave_sref__, ctx)
            self.__data[k] = new

    def __setitem_union(self, k: KT, old: VT | None, new: VT, u_ctx: UnionCtx) -> None:
        old_is_reactive = is_reactive(old)
        new_is_reactive = is_reactive(new)

        if old_is_reactive and new_is_reactive and union_key(old) == union_key(new):
            old.__syncwave_update__(new)
        else:
            if old_is_reactive:
                old.__syncwave_kill__()
            if new_is_reactive:
                new.__syncwave_init__(self.__syncwave_sref__, u_ctx[union_key(new)])
            self.__data[k] = new


@dataclass(frozen=True)
class SyncListCtx(Context, Generic[VT]):
    tp: type[SyncList[Any]]
    inner_ctx: Context | UnionCtx | None
    item_type_adapter: TypeAdapter[VT]


class SyncList(MutableSequence[VT], Reactive[SyncListCtx[VT]], _syncwave=True):
    """The reactive counterpart of `list`.

    When live, every change is validated and written to the JSON file, and changes to
    the file are applied in place. Created directly, it's inert and acts like a `list`
    (implements the `MutableSequence` interface, plus `sort` and `copy`).

    References to reactive items follow positions, not content. Slices aren't
    supported yet.

    Example:
    ```python
    from syncwave import SyncList, Syncwave

    syncwave = Syncwave()
    sync_list = syncwave.create_store(SyncList[int], name="sync_list")

    sync_list.append(1)
    sync_list.extend([2, 3])
    print(sync_list)
    # > [1, 2, 3]
    ```

    ---

    Abstract: Usage Documentation
        [SyncList](https://syncwave.dev/usage/collections/#synclist)

    """

    __data: list[VT]
    __syncwave_ctx__: SyncListCtx[VT]
    __syncwave_validated_as__: type[Self]
    __pydantic_serializer__: SchemaSerializer

    def __init__(self, iterable: Iterable[VT] = ()) -> None:
        """Create an inert `SyncList`, with the same arguments as `list`.

        Args:
            iterable: Initial items.

        """
        self.__data = list(iterable)

    @classmethod
    def __get_pydantic_core_schema__(cls, src: Any, handler: Handler) -> cs.CoreSchema:
        list_schema = (
            handler.generate_schema(GenericAlias(list, args))
            if (args := type_args(src, SyncList))
            else handler.generate_schema(list)
        )
        ser_schema = cs.wrap_serializer_function_ser_schema(
            _serializer_factory(cls, unwrap=cls.__data_unwrap), schema=list_schema
        )
        return cs.no_info_wrap_validator_function(
            _validator_factory(src, new=cls.__new, unwrap=cls.__data_unwrap),
            list_schema,
            serialization=ser_schema,
        )

    @classmethod
    def __new(cls, data: list[VT]) -> Self:
        self = object.__new__(cls)
        self.__data = data
        return self

    def __data_unwrap(self) -> list[VT]:
        return self.__data

    def __syncwave_init__(self, sref: StoreRef, ctx: SyncListCtx[VT]) -> None:
        self.__syncwave_state__ = SyncState.LIVE
        self.__syncwave_sref__ = sref
        self.__syncwave_ctx__ = ctx

        inner_ctx = ctx.inner_ctx
        # case 1: non-reactive content type
        if inner_ctx is None:
            pass
        # case 2: fixed reactive content type
        elif isinstance(inner_ctx, Context):
            for item in self.__data:
                item.__syncwave_init__(sref, inner_ctx)
        # case 3: union content type
        elif isinstance(inner_ctx, UnionCtx):
            for item in self.__data:
                if is_reactive(item):
                    item.__syncwave_init__(sref, inner_ctx[union_key(item)])
        else:
            unreachable()

    def __syncwave_kill__(self) -> None:
        self.__syncwave_state__ = SyncState.DEAD
        for item in self.__data:
            if is_reactive(item):
                item.__syncwave_kill__()

    def __syncwave_update__(self, new: Self) -> None:
        inner_ctx = self.__syncwave_ctx__.inner_ctx

        # case 1: non-reactive content type
        if inner_ctx is None:
            self.__data = new.__data
        # case 2: fixed reactive content type
        elif isinstance(inner_ctx, Context):
            old_len, new_len = len(self.__data), len(new.__data)
            # items to update
            for i in range(min(old_len, new_len)):
                old_item, new_item = self.__data[i], new.__data[i]
                old_item.__syncwave_update__(new_item)
            # items to add
            if new_len > old_len:
                for i in range(old_len, new_len):
                    new_item = new.__data[i]
                    new_item.__syncwave_init__(self.__syncwave_sref__, inner_ctx)
                    self.__data.append(new_item)
            # items to remove
            elif old_len > new_len:
                for _ in range(old_len - new_len):
                    old_item = self.__data.pop()
                    old_item.__syncwave_kill__()
        # case 3: union content type
        elif isinstance(inner_ctx, UnionCtx):
            old_len, new_len = len(self.__data), len(new.__data)
            # items to update
            for i in range(min(old_len, new_len)):
                old_item, new_item = self.__data[i], new.__data[i]
                self.__setitem_union(i, old_item, new_item, inner_ctx)
            # items to add
            if new_len > old_len:
                for i in range(old_len, new_len):
                    new_item = new.__data[i]
                    if is_reactive(new_item):
                        ctx = inner_ctx[union_key(new_item)]
                        new_item.__syncwave_init__(self.__syncwave_sref__, ctx)
                    self.__data.append(new_item)
            # items to remove
            elif old_len > new_len:
                for _ in range(old_len - new_len):
                    old_item = self.__data.pop()
                    if is_reactive(old_item):
                        old_item.__syncwave_kill__()
        else:
            unreachable()

    @reactive_op(inert_fn=list.__contains__, unwrap=__data_unwrap)
    def __contains__(self, value: VT, /) -> bool:
        if is_reactive(value):
            dead_guard(value)
        return value in self.__data

    @reactive_op(inert_fn=list.__getitem__, unwrap=__data_unwrap)
    def __getitem__(self, index: SupportsIndex, /) -> VT:
        i = self.__get_index(index)
        return detach(self.__data[i], self.__syncwave_ctx__.item_type_adapter)

    @mut_reactive_op(inert_fn=list.__setitem__, unwrap=__data_unwrap)
    def __setitem__(self, index: SupportsIndex, value: VT, /) -> None:
        i = self.__get_index(index)
        inner_ctx = self.__syncwave_ctx__.inner_ctx
        new_item = ingest(value, self.__syncwave_ctx__.item_type_adapter)

        # case 1: non-reactive content type
        if inner_ctx is None:
            self.__data[i] = new_item
        # case 2: fixed reactive content type
        elif isinstance(inner_ctx, Context):
            self.__data[i].__syncwave_update__(new_item)
        # case 3: union content type
        elif isinstance(inner_ctx, UnionCtx):
            old_item = self.__data[i]
            self.__setitem_union(i, old_item, new_item, inner_ctx)
        else:
            unreachable()

    @mut_reactive_op(inert_fn=list.__delitem__, unwrap=__data_unwrap)
    def __delitem__(self, index: SupportsIndex, /) -> None:
        i = self.__resolve_index(index, "list assignment index out of range")
        self.__delete_at(i)

    @reactive_op(inert_fn=list.__iter__, unwrap=__data_unwrap)
    def __iter__(self) -> Iterator[VT]:
        ta = self.__syncwave_ctx__.item_type_adapter
        return iter([detach(item, ta) for item in self.__data])

    @reactive_op(inert_fn=list.__reversed__, unwrap=__data_unwrap)
    def __reversed__(self) -> Iterator[VT]:
        ta = self.__syncwave_ctx__.item_type_adapter
        return iter([detach(item, ta) for item in reversed(self.__data)])

    @reactive_op(inert_fn=list.__len__, unwrap=__data_unwrap)
    def __len__(self) -> int:
        return len(self.__data)

    @reactive_op(inert_fn=list.index, unwrap=__data_unwrap)
    def index(
        self,
        value: VT,
        start: SupportsIndex = 0,
        stop: SupportsIndex = sys.maxsize,
        /,
    ) -> int:
        """Return the first index of `value`, raising `ValueError` if not found."""
        if is_reactive(value):
            dead_guard(value)
        return self.__data.index(value, start, stop)

    @reactive_op(inert_fn=list.count, unwrap=__data_unwrap)
    def count(self, value: VT, /) -> int:
        """Return the number of occurrences of `value`."""
        if is_reactive(value):
            dead_guard(value)
        return self.__data.count(value)

    @mut_reactive_op(inert_fn=list.append, unwrap=__data_unwrap)
    def append(self, value: VT, /) -> None:
        """Append `value` to the end of the list."""
        new_item = ingest(value, self.__syncwave_ctx__.item_type_adapter)
        self.__init_item(new_item)
        self.__data.append(new_item)

    @mut_reactive_op(inert_fn=list.extend, unwrap=__data_unwrap)
    def extend(self, values: Iterable[VT], /) -> None:
        """Extend the list by appending items from `values`.

        When live, all incoming items are validated before any change is applied.
        """
        ta = self.__syncwave_ctx__.item_type_adapter
        new_items = [ingest(item, ta) for item in values]
        for item in new_items:
            self.__init_item(item)
        self.__data.extend(new_items)

    @mut_reactive_op(inert_fn=list.insert, unwrap=__data_unwrap)
    def insert(self, index: SupportsIndex, value: VT, /) -> None:
        """Insert `value` before `index`.

        When live with reactive items, existing references follow positions rather than
        item identity.
        """
        i = self.__get_index(index)
        new_item = ingest(value, self.__syncwave_ctx__.item_type_adapter)

        if i >= len(self.__data):
            self.__init_item(new_item)
            self.__data.append(new_item)
            return
        if self.__syncwave_ctx__.inner_ctx is None:
            self.__data.insert(i, new_item)
            return

        data_copy = self.__clone_data()
        data_copy.insert(i, new_item)
        self.__syncwave_update__(self.__new(data_copy))

    @mut_reactive_op(inert_fn=list.pop, unwrap=__data_unwrap)
    def pop(self, index: SupportsIndex = -1, /) -> VT:
        """Remove and return the item at `index` (default last).

        When live, a popped reactive item is killed (`SyncState.DEAD`) before it is
        returned. Raises `IndexError` if the list is empty or `index` is out of range.
        """
        if not self.__data:
            raise IndexError("pop from empty list")
        i = self.__resolve_index(index, "pop index out of range")

        if self.__syncwave_ctx__.inner_ctx is None:
            return self.__data.pop(i)
        if i == len(self.__data) - 1:
            old_item = self.__data.pop()
            if is_reactive(old_item):
                old_item.__syncwave_kill__()
            return old_item

        data_copy = self.__clone_data()
        popped = data_copy.pop(i)
        self.__syncwave_update__(self.__new(data_copy))
        if is_reactive(popped):
            self.__init_item(popped)
            popped.__syncwave_kill__()
        return popped

    @mut_reactive_op(inert_fn=list.remove, unwrap=__data_unwrap)
    def remove(self, value: VT, /) -> None:
        """Remove the first occurrence of `value`, raising `ValueError` if absent."""
        if is_reactive(value):
            dead_guard(value)
        i = self.__data.index(value)
        self.__delete_at(i)

    @mut_reactive_op(inert_fn=list.clear, unwrap=__data_unwrap)
    def clear(self) -> None:
        """Remove all items from the list."""
        for item in self.__data:
            if is_reactive(item):
                item.__syncwave_kill__()
        self.__data.clear()

    @mut_reactive_op(inert_fn=list.reverse, unwrap=__data_unwrap)
    def reverse(self) -> None:
        """Reverse the list in place.

        When live with reactive items, existing references follow positions rather than
        item identity.
        """
        if len(self.__data) <= 1:
            return
        if self.__syncwave_ctx__.inner_ctx is None:
            self.__data.reverse()
            return
        data_copy = self.__clone_data()
        data_copy.reverse()
        self.__syncwave_update__(self.__new(data_copy))

    @overload
    def sort(
        self: SyncList[SupportsRichComparisonT],
        *,
        key: None = None,
        reverse: bool = False,
    ) -> None: ...
    @overload
    def sort(
        self,
        *,
        key: F[[VT], SupportsRichComparison],
        reverse: bool = False,
    ) -> None: ...

    @mut_reactive_op(inert_fn=list.sort, unwrap=__data_unwrap)
    def sort(self, *, key: Any = None, reverse: bool = False) -> None:
        """Sort the list in ascending order in place.

        When live with reactive items, existing references follow positions rather than
        item identity.
        """
        if self.__syncwave_ctx__.inner_ctx is None:
            self.__data.sort(key=key, reverse=reverse)
            return
        data_copy = self.__clone_data()
        data_copy.sort(key=key, reverse=reverse)
        self.__syncwave_update__(self.__new(data_copy))

    def __iadd_inert(self, values: Iterable[VT], /) -> Self:
        self.__data += values
        return self

    @mut_reactive_op(inert_fn=__iadd_inert)
    def __iadd__(self, values: Iterable[VT], /) -> Self:
        ta = self.__syncwave_ctx__.item_type_adapter
        new_items = [ingest(item, ta) for item in values]
        for item in new_items:
            self.__init_item(item)
        self.__data.extend(new_items)
        return self

    def __str__(self) -> str:
        return str(self.__data)

    def __repr__(self) -> str:
        return f"<{self.__data!r} ({self.__syncwave_state__.value})>"

    @reactive_op()
    def __copy__(self) -> Self:
        return self.__new(list(self))

    @reactive_op()
    def __deepcopy__(self, memo: dict[int, Any]) -> Self:
        return self.__new(deepcopy(self.__data, memo))

    def copy(self) -> Self:
        """Return a shallow, inert copy of the list."""
        return self.__copy__()

    @reactive_op()
    def __eq__(self, other: object, /) -> bool:
        if isinstance(other, list):
            return self.__data == other
        if isinstance(other, SyncList):
            return self.__data == dead_guard(other).__data
        return NotImplemented

    __hash__ = None

    def __init_item(self, item: VT) -> None:
        inner_ctx = self.__syncwave_ctx__.inner_ctx
        if isinstance(inner_ctx, Context):
            item.__syncwave_init__(self.__syncwave_sref__, inner_ctx)
        elif isinstance(inner_ctx, UnionCtx) and is_reactive(item):
            item.__syncwave_init__(self.__syncwave_sref__, inner_ctx[union_key(item)])

    def __clone_data(self) -> list[VT]:
        ta = self.__syncwave_ctx__.item_type_adapter
        return [ingest(item, ta) for item in self.__data]

    def __delete_at(self, i: int) -> None:
        if self.__syncwave_ctx__.inner_ctx is None:
            del self.__data[i]
            return
        if i == len(self.__data) - 1:
            old_item = self.__data.pop()
            if is_reactive(old_item):
                old_item.__syncwave_kill__()
            return

        data_copy = self.__clone_data()
        del data_copy[i]
        self.__syncwave_update__(self.__new(data_copy))

    def __setitem_union(self, i: int, old: VT, new: VT, u_ctx: UnionCtx) -> None:
        old_is_reactive = is_reactive(old)
        new_is_reactive = is_reactive(new)

        if old_is_reactive and new_is_reactive and union_key(old) == union_key(new):
            old.__syncwave_update__(new)
        else:
            if old_is_reactive:
                old.__syncwave_kill__()
            if new_is_reactive:
                new.__syncwave_init__(self.__syncwave_sref__, u_ctx[union_key(new)])
            self.__data[i] = new

    def __resolve_index(self, index: Any, err: str) -> int:
        i = self.__get_index(index)
        n = len(self.__data)
        if i < 0:
            i += n
        if not (0 <= i < n):
            raise IndexError(err)
        return i

    @staticmethod
    def __get_index(index: Any) -> int:
        if isinstance(index, int):
            return index
        if isinstance(index, SupportsIndex):
            return index.__index__()
        if isinstance(index, slice):
            raise TypeError("Slice indices are not supported (yet).")
        tp_name = type(index).__qualname__
        raise TypeError(f"SyncList indices must be integers, not {tp_name}.")


@dataclass(frozen=True)
class SyncSetCtx(Context, Generic[VT]):
    tp: type[SyncSet[Any]]
    inner_ctx: None  # never holds reactive items
    item_type_adapter: TypeAdapter[VT]


class SyncSet(MutableSet[VT], Reactive[SyncSetCtx[VT]], _syncwave=True):
    """The reactive counterpart of `set`.

    When live, every change is validated and written to the JSON file (as an array),
    and changes to the file are applied in place. Created directly, it's inert and acts
    like a `set` (implements the `MutableSet` interface, plus `update` and `copy`).

    Items must be hashable, so they can't be reactive.

    Example:
    ```python
    from syncwave import SyncSet, Syncwave

    syncwave = Syncwave()
    sync_set: SyncSet[int] = syncwave.create_store(SyncSet[int], name="sync_set")

    sync_set.add(1)
    sync_set.add(2)
    sync_set.discard(2)
    print(sync_set)
    # > {1}
    ```

    ---

    Abstract: Usage Documentation
        [SyncSet](https://syncwave.dev/usage/collections/#syncset)

    """

    # SyncSet cannot hold reactive items because a reactive item is mutable
    __data: set[VT]
    __syncwave_ctx__: SyncSetCtx[VT]
    __syncwave_validated_as__: type[Self]
    __pydantic_serializer__: SchemaSerializer

    def __init__(self, iterable: Iterable[VT] = ()) -> None:
        """Create an inert `SyncSet`, with the same arguments as `set`.

        Args:
            iterable: Initial items.

        """
        self.__data = set(iterable)

    @classmethod
    def __get_pydantic_core_schema__(cls, src: Any, handler: Handler) -> cs.CoreSchema:
        set_schema = (
            handler.generate_schema(GenericAlias(set, args))
            if (args := type_args(src, SyncSet))
            else handler.generate_schema(set)
        )
        ser_schema = cs.wrap_serializer_function_ser_schema(
            _serializer_factory(cls, unwrap=cls.__data_unwrap), schema=set_schema
        )
        return cs.no_info_wrap_validator_function(
            _validator_factory(src, new=cls.__new, unwrap=cls.__data_unwrap),
            set_schema,
            serialization=ser_schema,
        )

    @classmethod
    def __new(cls, data: set[VT]) -> Self:
        self = object.__new__(cls)
        self.__data = data
        return self

    def __data_unwrap(self) -> set[VT]:
        return self.__data

    def __syncwave_init__(self, sref: StoreRef, ctx: SyncSetCtx[VT]) -> None:
        self.__syncwave_state__ = SyncState.LIVE
        self.__syncwave_sref__ = sref
        self.__syncwave_ctx__ = ctx
        # no need to loop through items since set can't hold reactive items

    def __syncwave_kill__(self) -> None:
        # no need to loop through items since set can't hold reactive items
        self.__syncwave_state__ = SyncState.DEAD

    def __syncwave_update__(self, new: Self) -> None:
        self.__data = new.__data

    @reactive_op(inert_fn=set.__contains__, unwrap=__data_unwrap)
    def __contains__(self, value: VT, /) -> bool:
        return value in self.__data

    @reactive_op(inert_fn=set.__iter__, unwrap=__data_unwrap)
    def __iter__(self) -> Iterator[VT]:
        # first convert to a list so the iterator is over a frozen object
        return iter(list(self.__data))

    @reactive_op(inert_fn=set.__len__, unwrap=__data_unwrap)
    def __len__(self) -> int:
        return len(self.__data)

    @reactive_op()
    def isdisjoint(self, other: Iterable[Any], /) -> bool:
        """Return `True` if the set has no elements in common with `other`."""
        other = set(other) if isinstance(other, SyncSet) else other
        return self.__data.isdisjoint(other)

    @reactive_op()
    def __le__(self, other: AbstractSet[Any], /) -> bool:
        if (other_set := _unwrap_set_operand(other)) is None:
            return NotImplemented
        return self.__data <= other_set

    @reactive_op()
    def __lt__(self, other: AbstractSet[Any], /) -> bool:
        if (other_set := _unwrap_set_operand(other)) is None:
            return NotImplemented
        return self.__data < other_set

    @reactive_op()
    def __ge__(self, other: AbstractSet[Any], /) -> bool:
        if (other_set := _unwrap_set_operand(other)) is None:
            return NotImplemented
        return self.__data >= other_set

    @reactive_op()
    def __gt__(self, other: AbstractSet[Any], /) -> bool:
        if (other_set := _unwrap_set_operand(other)) is None:
            return NotImplemented
        return self.__data > other_set

    @reactive_op()
    def __or__(self, other: AbstractSet[T], /) -> SyncSet[VT | T]:
        if (other_set := _unwrap_set_operand(other)) is None:
            return NotImplemented
        return SyncSet(self.__data | other_set)

    @reactive_op()
    def __and__(self, other: AbstractSet[Any], /) -> Self:
        if (other_set := _unwrap_set_operand(other)) is None:
            return NotImplemented
        return self.__new(self.__data & other_set)

    @reactive_op()
    def __sub__(self, other: AbstractSet[Any], /) -> Self:
        if (other_set := _unwrap_set_operand(other)) is None:
            return NotImplemented
        return self.__new(self.__data - other_set)

    @reactive_op()
    def __xor__(self, other: AbstractSet[T], /) -> SyncSet[VT | T]:
        if (other_set := _unwrap_set_operand(other)) is None:
            return NotImplemented
        return SyncSet(self.__data ^ other_set)

    @mut_reactive_op(inert_fn=set.add, unwrap=__data_unwrap)
    def add(self, value: VT, /) -> None:
        """Add `value` to the set."""
        new_item = ingest(value, self.__syncwave_ctx__.item_type_adapter)
        self.__data.add(new_item)

    @mut_reactive_op(inert_fn=set.discard, unwrap=__data_unwrap)
    def discard(self, value: VT, /) -> None:
        """Remove `value` from the set if it is present."""
        self.__data.discard(value)

    @mut_reactive_op(inert_fn=set.remove, unwrap=__data_unwrap)
    def remove(self, value: VT, /) -> None:
        """Remove `value` from the set, raising `KeyError` if absent."""
        self.__data.remove(value)

    @mut_reactive_op(inert_fn=set.pop, unwrap=__data_unwrap)
    def pop(self) -> VT:
        """Remove and return an arbitrary element, raising `KeyError` if empty."""
        return self.__data.pop()

    @mut_reactive_op(inert_fn=set.clear, unwrap=__data_unwrap)
    def clear(self) -> None:
        """Remove all elements from the set."""
        self.__data.clear()

    @mut_reactive_op(inert_fn=set.update, unwrap=__data_unwrap)
    def update(self, *others: Iterable[VT]) -> None:
        """Update the set, adding elements from all `others`.

        When live, all incoming items are validated before any change is applied.
        """
        ta = self.__syncwave_ctx__.item_type_adapter
        new_items = [
            ingest(item, ta)
            for other in others
            for item in (set(other) if isinstance(other, SyncSet) else other)
        ]
        self.__data.update(new_items)

    def __inplace_inert(self, other: Any, op: F[[set[VT], Any], Any]) -> Self:
        if (other_set := _unwrap_set_operand(other)) is None:
            return NotImplemented
        op(self.__data, other_set)
        return self

    @mut_reactive_op(inert_fn=lambda s, o: s.__inplace_inert(o, operator.ior))
    def __ior__(self, other: AbstractSet[VT], /) -> Self:
        if (other_set := _unwrap_set_operand(other)) is None:
            return NotImplemented
        ta = self.__syncwave_ctx__.item_type_adapter
        new_items = [ingest(item, ta) for item in other_set]
        self.__data.update(new_items)
        return self

    @mut_reactive_op(inert_fn=lambda s, o: s.__inplace_inert(o, operator.iand))
    def __iand__(self, other: AbstractSet[Any], /) -> Self:
        if (other_set := _unwrap_set_operand(other)) is None:
            return NotImplemented
        self.__data &= other_set
        return self

    @mut_reactive_op(inert_fn=lambda s, o: s.__inplace_inert(o, operator.isub))
    def __isub__(self, other: AbstractSet[Any], /) -> Self:
        if (other_set := _unwrap_set_operand(other)) is None:
            return NotImplemented
        self.__data -= other_set
        return self

    @mut_reactive_op(inert_fn=lambda s, o: s.__inplace_inert(o, operator.ixor))
    def __ixor__(self, other: AbstractSet[VT], /) -> Self:
        if (other_set := _unwrap_set_operand(other)) is None:
            return NotImplemented
        ta = self.__syncwave_ctx__.item_type_adapter
        self.__data ^= {ingest(item, ta) for item in other_set}
        return self

    def __str__(self) -> str:
        return str(self.__data)

    def __repr__(self) -> str:
        return f"<{self.__data!r} ({self.__syncwave_state__.value})>"

    @reactive_op()
    def __copy__(self) -> Self:
        return self.__new(set(self.__data))

    @reactive_op()
    def __deepcopy__(self, memo: dict[int, Any]) -> Self:
        return self.__new(deepcopy(self.__data, memo))

    def copy(self) -> Self:
        """Return a shallow, inert copy of the set."""
        return self.__copy__()

    @reactive_op()
    def __eq__(self, other: object, /) -> bool:
        if isinstance(other, (set, frozenset)):
            return self.__data == other
        if isinstance(other, SyncSet):
            return self.__data == dead_guard(other).__data
        return NotImplemented

    __hash__ = None


def _unwrap_set_operand(other: Any) -> set[Any] | frozenset[Any] | None:
    if isinstance(other, SyncSet):
        return set(other)
    if isinstance(other, (set, frozenset)):
        return other
    if isinstance(other, AbstractSet):
        return set(other)
    return None


CT = TypeVar("CT", bound=SyncDict[Any, Any] | SyncList[Any] | SyncSet[Any])
ValFn: TypeAlias = cs.NoInfoWrapValidatorFunction
SerFn: TypeAlias = cs.WrapSerializerFunction


def _validator_factory(tp: type[CT], new: F[[Any], CT], unwrap: F[[CT], Any]) -> ValFn:
    origin = get_origin(tp) or tp

    def validate(value: Any, handler: cs.ValidatorFunctionWrapHandler) -> CT:
        if is_reactive(value):
            dead_guard(value)
            if isinstance(value, origin):
                value = unwrap(value)
        validated = new(handler(value))
        validated.__syncwave_validated_as__ = tp
        return validated

    return validate


def _serializer_factory(cls: type[CT], unwrap: F[[CT], Any]) -> SerFn:
    def serialize(value: Any, handler: cs.SerializerFunctionWrapHandler) -> Any:
        if isinstance(value, cls):
            return handler(unwrap(value))
        return handler(value)  # plain-value fallback, e.g. an un-validated default

    return serialize


# Serialization "as Any" uses __pydantic_serializer__; schema hook is not called.
SyncDict.__pydantic_serializer__ = TypeAdapter(SyncDict[Any, Any]).serializer
SyncList.__pydantic_serializer__ = TypeAdapter(SyncList[Any]).serializer
SyncSet.__pydantic_serializer__ = TypeAdapter(SyncSet[Any]).serializer

SyncCollection.register(SyncDict)
SyncCollection.register(SyncList)
SyncCollection.register(SyncSet)


def _register_forbidden(*args: Any, **kwargs: Any) -> NoReturn:
    """SyncCollection does not support class registration."""
    raise TypeError("SyncCollection does not support class registration.")


SyncCollection.register = _register_forbidden  # ty: ignore[invalid-assignment]
