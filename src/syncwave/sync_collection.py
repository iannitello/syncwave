# There's a problem with implementing SyncDict, SyncList, and SyncSet using the abstract
# collections.abc classes because the "free" mixins are not thread-safe.
# This is a temporary solution just to make it easier to implement.


from __future__ import annotations

from abc import ABCMeta
from collections.abc import (
    Callable as F,
    Iterable,
    Iterator,
    Mapping,
    MutableMapping,
    MutableSequence,
    MutableSet,
)
from copy import deepcopy
from dataclasses import dataclass
from inspect import isclass
from types import GenericAlias
from typing import (
    Any,
    Generic,
    NoReturn,
    Self,
    SupportsIndex,
    TypeAlias,
    final,
    get_args,
    get_origin,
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
    the file are applied in place. Created directly, it's inert and acts like a `dict`.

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
        for value in self.__data.values():
            if is_reactive(value):
                value.__syncwave_kill__()
        self.__syncwave_state__ = SyncState.DEAD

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

    @reactive_op(inert_fn=dict.__getitem__, unwrap=__data_unwrap)
    def __getitem__(self, key: KT) -> VT:
        return detach(self.__data[key], self.__syncwave_ctx__.value_type_adapter)

    @mut_reactive_op(inert_fn=dict.__setitem__, unwrap=__data_unwrap)
    def __setitem__(self, key: KT, value: VT) -> None:
        inner_ctx = self.__syncwave_ctx__.inner_ctx
        key = ingest(key, self.__syncwave_ctx__.key_type_adapter)
        new_value = ingest(value, self.__syncwave_ctx__.value_type_adapter)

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

    @mut_reactive_op(inert_fn=dict.__delitem__, unwrap=__data_unwrap)
    def __delitem__(self, key: KT) -> None:
        old_value = self.__data.pop(key)
        if is_reactive(old_value):
            old_value.__syncwave_kill__()

    @reactive_op(inert_fn=dict.__iter__, unwrap=__data_unwrap)
    def __iter__(self) -> Iterator[KT]:
        # first convert to a list so the iterator is over a frozen object
        return iter(list(self.__data))

    @reactive_op(inert_fn=dict.__len__, unwrap=__data_unwrap)
    def __len__(self) -> int:
        return len(self.__data)

    def __str__(self) -> str:
        return str(self.__data)

    def __repr__(self) -> str:
        return f"<{self.__data!r} ({self.__syncwave_state__.value})>"

    @reactive_op()
    def __copy__(self) -> Self:
        return self.__new(dict(self))

    @reactive_op()
    def __deepcopy__(self, memo: dict[int, Any]) -> Self:
        return self.__new(deepcopy(self.__data, memo))

    copy = __copy__

    @reactive_op()
    def __eq__(self, other: Any, /) -> bool:
        if isinstance(other, dict):
            return self.__data == other
        if isinstance(other, SyncDict):
            return self.__data == dead_guard(other).__data
        return NotImplemented

    __hash__ = None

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
    the file are applied in place. Created directly, it's inert and acts like a `list`.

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
        for item in self.__data:
            if is_reactive(item):
                item.__syncwave_kill__()
        self.__syncwave_state__ = SyncState.DEAD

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

    @reactive_op(inert_fn=list.__getitem__, unwrap=__data_unwrap)
    def __getitem__(self, index: SupportsIndex) -> VT:
        i = self.__get_index(index)
        return detach(self.__data[i], self.__syncwave_ctx__.item_type_adapter)

    @mut_reactive_op(inert_fn=list.__setitem__, unwrap=__data_unwrap)
    def __setitem__(self, index: SupportsIndex, value: VT) -> None:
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
    def __delitem__(self, index: SupportsIndex) -> None:
        i = self.__get_index(index)
        if self.__syncwave_ctx__.inner_ctx is None:
            del self.__data[i]
            return

        data_copy = self.__roundtrip_copy()
        del data_copy[i]
        self_copy = self.__new(data_copy)
        self.__syncwave_update__(self_copy)

    @reactive_op(inert_fn=list.__len__, unwrap=__data_unwrap)
    def __len__(self) -> int:
        return len(self.__data)

    @mut_reactive_op(inert_fn=list.insert, unwrap=__data_unwrap)
    def insert(self, index: SupportsIndex, value: VT) -> None:  # ruff: ignore[undocumented-public-method]
        i = self.__get_index(index)
        inner_ctx = self.__syncwave_ctx__.inner_ctx
        new_item = ingest(value, self.__syncwave_ctx__.item_type_adapter)

        if inner_ctx is None:
            self.__data.insert(i, new_item)
            return

        data_copy = self.__roundtrip_copy()
        data_copy.insert(i, new_item)
        self_copy = self.__new(data_copy)
        self.__syncwave_update__(self_copy)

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

    copy = __copy__

    @reactive_op()
    def __eq__(self, other: Any, /) -> bool:
        if isinstance(other, list):
            return self.__data == other
        if isinstance(other, SyncList):
            return self.__data == dead_guard(other).__data
        return NotImplemented

    __hash__ = None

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

    def __roundtrip_copy(self) -> list[VT]:
        ta = self.__syncwave_ctx__.item_type_adapter
        return [ta.validate_python(ta.dump_python(item)) for item in self.__data]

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
    like a `set`.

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
    def __contains__(self, value: Any) -> bool:
        return value in self.__data

    @reactive_op(inert_fn=set.__iter__, unwrap=__data_unwrap)
    def __iter__(self) -> Iterator[VT]:
        # first convert to a list so the iterator is over a frozen object
        return iter(list(self.__data))

    @reactive_op(inert_fn=set.__len__, unwrap=__data_unwrap)
    def __len__(self) -> int:
        return len(self.__data)

    @mut_reactive_op(inert_fn=set.add, unwrap=__data_unwrap)
    def add(self, value: VT) -> None:  # ruff: ignore[undocumented-public-method]
        new_item = ingest(value, self.__syncwave_ctx__.item_type_adapter)
        self.__data.add(new_item)

    @mut_reactive_op(inert_fn=set.discard, unwrap=__data_unwrap)
    def discard(self, value: VT) -> None:  # ruff: ignore[undocumented-public-method]
        if value in self.__data:
            self.__data.discard(value)

    def __str__(self) -> str:
        return str(self.__data)

    def __repr__(self) -> str:
        return f"<{self.__data!r} ({self.__syncwave_state__.value})>"

    @reactive_op()
    def __copy__(self) -> Self:
        return self.__new(set(self))

    @reactive_op()
    def __deepcopy__(self, memo: dict[int, Any]) -> Self:
        return self.__new(deepcopy(self.__data, memo))

    copy = __copy__

    @reactive_op()
    def __eq__(self, other: Any, /) -> bool:
        if isinstance(other, (set, frozenset)):
            return self.__data == other
        if isinstance(other, SyncSet):
            return self.__data == dead_guard(other).__data
        return NotImplemented

    __hash__ = None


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
